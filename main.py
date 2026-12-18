import os, threading, requests, time, json, urllib.parse, hmac, hashlib, math, concurrent.futures
from flask import Flask
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler
from datetime import date, datetime

BOT_TOKEN=os.getenv("BOT_TOKEN","").strip(); BINANCE_API_KEY=os.getenv("BINANCE_API_KEY","").strip()
BINANCE_API_SECRET=os.getenv("BINANCE_API_SECRET","").strip(); BINANCE_SECRET=BINANCE_API_SECRET or os.getenv("BINANCE_SECRET","").strip()
PORT=int(os.getenv("PORT","10000")); BINANCE_PROXY=os.getenv("BINANCE_PROXY","").strip()
app=Flask(__name__); DATA_DIR="/data" if os.path.exists("/data") else "/tmp"
ACTIVE_FILE=f"{DATA_DIR}/active.json"; DAILY_FILE=f"{DATA_DIR}/daily.json"; CHAT_FILE=f"{DATA_DIR}/chat.json"
PENDING_FILE=f"{DATA_DIR}/pending.json"; ALERT_FILE=f"{DATA_DIR}/last_alert.json"; PAPER_FILE=f"{DATA_DIR}/paper.json"
CACHE={}; LOCK=threading.Lock(); CACHE_LOCK=threading.Lock(); HEADERS={"User-Agent":"SKELLY-V99.1"}
PROXIES={"http":BINANCE_PROXY,"https":BINANCE_PROXY} if BINANCE_PROXY else None; EXCHANGE_CACHE={"time":0,"data":None}
SYMBOL_FIX={"PEPEUSDT":"1000PEPEUSDT","FLOKIUSDT":"1000FLOKIUSDT","BONKUSDT":"1000BONKUSDT","SHIBUSDT":"1000SHIBUSDT","RATSUSDT":"1000RATSUSDT","SATSUSDT":"1000SATSUSDT","LUNCUSDT":"1000LUNCUSDT","XECUSDT":"1000XECUSDT"}
def fix_symbol(s): return SYMBOL_FIX.get(s,s)
def binance_signed_request(method,endpoint,params=None):
    if not BINANCE_API_KEY or not BINANCE_SECRET: return None
    try:
        p=dict(params or {}); p['timestamp']=int(time.time()*1000); p['recvWindow']=10000
        q=urllib.parse.urlencode(p); sig=hmac.new(BINANCE_SECRET.encode(),q.encode(),hashlib.sha256).hexdigest()
        r=requests.request(method,f"https://fapi.binance.com{endpoint}?{q}&signature={sig}",headers={"X-MBX-APIKEY":BINANCE_API_KEY},proxies=PROXIES,timeout=10)
        print(endpoint,r.status_code,r.text[:300]); return r.json() if r.status_code==200 else {"error":r.text,"code":r.status_code}
    except Exception as e: return {"error":str(e)}
def get_futures_balance():
    d=binance_signed_request("GET","/fapi/v2/balance")
    if isinstance(d,list):
        for b in d:
            if b.get('asset')=='USDT':
                try: return float(b.get('balance',0))
                except: pass
    return 0.0
def get_exchange_info():
    if EXCHANGE_CACHE["data"] and time.time()-EXCHANGE_CACHE["time"]<3600: return EXCHANGE_CACHE["data"]
    try:
        r=requests.get("https://fapi.binance.com/fapi/v1/exchangeInfo",headers=HEADERS,timeout=10,proxies=PROXIES).json()
        EXCHANGE_CACHE["data"]=r; EXCHANGE_CACHE["time"]=time.time(); return r
    except: return EXCHANGE_CACHE["data"] or {}
def get_symbol_filters(symbol):
    symbol=fix_symbol(symbol); a,b,c=1.0,1.0,0.0000001
    for s in get_exchange_info().get('symbols',[]):
        if s['symbol']==symbol:
            for f in s['filters']:
                if f['filterType']=='LOT_SIZE': a,b=float(f['minQty']),float(f['stepSize'])
                if f['filterType']=='PRICE_FILTER': c=float(f['tickSize'])
    return a,b,c
def round_price(p,tick): return round(p,max(0,int(round(-math.log10(tick),0)) if tick<1 else 0))
def place_order(symbol,side,typ,quantity=None,stop_price=None,reduce_only=False):
    symbol=fix_symbol(symbol); p={"symbol":symbol,"side":side,"type":typ}
    if quantity is not None: p["quantity"]=quantity
    if stop_price is not None: p["stopPrice"]=round_price(stop_price,get_symbol_filters(symbol)[2])
    if reduce_only: p["reduceOnly"]="true"
    return binance_signed_request("POST","/fapi/v1/order",p)
def place_real_trade(symbol,direction,entry,sl,tp1,bal):
    try:
        rs=fix_symbol(symbol); binance_signed_request("POST","/fapi/v1/leverage",{"symbol":rs,"leverage":3})
        minq,step,_=get_symbol_filters(rs)
        usdt=min(15.0,max(3.0,round(bal*0.005*3,2))) if bal>=20 else max(1.0,round(bal*0.45,2))
        qty=round(math.floor((usdt*3/entry)/step)*step,max(0,int(round(-math.log10(step),0)) if step<1 else 0))
        if qty<minq: qty=minq
        side="BUY" if direction=="BUY" else "SELL"; cs="SELL" if direction=="BUY" else "BUY"
        res=place_order(rs,side,"MARKET",quantity=qty)
        if res and isinstance(res,dict) and res.get("orderId"):
            time.sleep(0.6); print("SL",place_order(rs,cs,"STOP_MARKET",quantity=qty,stop_price=sl,reduce_only=True))
            print("TP",place_order(rs,cs,"TAKE_PROFIT_MARKET",quantity=qty,stop_price=tp1,reduce_only=True))
        return res,qty,usdt,rs
    except Exception as e: return {"error":str(e)},0,0,symbol
def close_real_position(symbol):
    rs=fix_symbol(symbol); d=binance_signed_request("GET","/fapi/v2/positionRisk",{"symbol":rs})
    if isinstance(d,list):
        for p in d:
            amt=float(p.get("positionAmt",0))
            if amt: return place_order(rs,"SELL" if amt>0 else "BUY","MARKET",quantity=abs(amt),reduce_only=True)
    return {"error":"No open position"}
def get_real_alt_futures():
    try:
        perp=[s['symbol'] for s in get_exchange_info().get('symbols',[]) if s.get('status')=='TRADING' and s.get('contractType')=='PERPETUAL' and s.get('quoteAsset')=='USDT']
        t=requests.get("https://fapi.binance.com/fapi/v1/ticker/24hr",headers=HEADERS,timeout=10,proxies=PROXIES).json()
        t=[x for x in t if x['symbol'] in perp]; t.sort(key=lambda x:float(x.get('quoteVolume',0)),reverse=True)
        return [x['symbol'] for x in t[:80]]
    except: return ["BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT","XRPUSDT","DOGEUSDT","AVAXUSDT","LINKUSDT","1000PEPEUSDT","WIFUSDT","ENAUSDT","SUIUSDT","NEARUSDT","ONDOUSDT"]
def load_json(p,d):
    try:
        if os.path.exists(p):
            with LOCK:
                with open(p) as f: return json.load(f)
    except: pass
    return d
def save_json(p,data):
    try:
        with LOCK:
            with open(p+".tmp",'w') as f: json.dump(data,f)
            os.replace(p+".tmp",p)
    except: pass
def get_daily():
    d=load_json(DAILY_FILE,{}); t=str(date.today())
    if d.get("date")!=t: d={"date":t,"wins":0,"losses":0,"trades":0,"pnl":0.0}; save_json(DAILY_FILE,d)
    return d
def get_active(): return load_json(ACTIVE_FILE,{})
def set_active(d): save_json(ACTIVE_FILE,d)
def clear_active(): save_json(ACTIVE_FILE,{})
def get_pending(): return load_json(PENDING_FILE,{})
def set_pending(d): save_json(PENDING_FILE,d)
def clear_pending(): save_json(PENDING_FILE,{})
def save_chat(c): save_json(CHAT_FILE,{"id":c})
def get_chat(): return load_json(CHAT_FILE,{}).get("id")
@app.get("/")
def home(): return f"V99.1 Bal ${get_futures_balance():.2f}",200
@app.get("/health")
def health(): return "OK V99.1",200
def fmt(v):
    v=float(v); return f"{v:.5f}" if v>=1 else f"{v:.6f}" if v>=0.01 else f"{v:.8f}".rstrip('0').rstrip('.')
def get_klines(sym,interval="15m"):
    sym=fix_symbol(sym); key=f"{sym}_{interval}"
    with CACHE_LOCK:
        if key in CACHE and time.time()-CACHE[key][0]<40: return CACHE[key][1]
    for url in ["https://fapi.binance.com/fapi/v1/klines","https://data-api.binance.vision/api/v3/klines"]:
        try:
            r=requests.get(url,params={"symbol":sym,"interval":interval,"limit":200},headers=HEADERS,timeout=7,proxies=PROXIES).json()
            if isinstance(r,list) and len(r)>=70:
                kl=[{"o":float(x[1]),"h":float(x[2]),"l":float(x[3]),"c":float(x[4]),"v":float(x[5]),"t":int(x[0])} for x in r]
                with CACHE_LOCK: CACHE[key]=(time.time(),kl)
                return kl
        except: continue
    return []
def get_price(sym):
    try:
        r=requests.get("https://fapi.binance.com/fapi/v1/ticker/price",params={"symbol":fix_symbol(sym)},headers=HEADERS,timeout=3,proxies=PROXIES).json()
        if "price" in r: return float(r["price"])
    except: pass
    kl=get_klines(sym); return kl[-1]["c"] if kl else None
def ema(a,p):
    if len(a)<p: return sum(a)/len(a) if a else 0
    k=2/(p+1); e=sum(a[:p])/p
    for x in a[p:]: e=(x-e)*k+e
    return e
def sma(a,p): return sum(a[-p:])/p if len(a)>=p else sum(a)/len(a)
def rsi_series(c,p=14):
    g=[0]*len(c); l=[0]*len(c)
    for i in range(1,len(c)):
        d=c[i]-c[i-1]; g[i]=d if d>0 else 0; l[i]=-d if d<0 else 0
    ag=sum(g[1:p+1])/p; al=sum(l[1:p+1])/p; out=[50]*len(c)
    for i in range(p,len(c)):
        if i>p: ag=(ag*(p-1)+g[i])/p; al=(al*(p-1)+l[i])/p
        out[i]=75 if al==0 else 100-(100/(1+ag/al))
    return out
def adx_calc(kl):
    try:
        h=[k["h"] for k in kl]; l=[k["l"] for k in kl]; c=[k["c"] for k in kl]; tr=[]; pd=[]; md=[]
        for i in range(1,len(kl)):
            up=h[i]-h[i-1]; dn=l[i-1]-l[i]; pd.append(up if up>dn and up>0 else 0); md.append(dn if dn>up and dn>0 else 0)
            tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
        a=sum(tr[-14:])/14; pdi=100*sum(pd[-14:])/14/a; mdi=100*sum(md[-14:])/14/a
        return max(8,min(65,100*abs(pdi-mdi)/(pdi+mdi))) if a and pdi+mdi else 14
    except: return 14
def atr_calc(kl):
    tr=[max(kl[i]["h"]-kl[i]["l"],abs(kl[i]["h"]-kl[i-1]["c"]),abs(kl[i]["l"]-kl[i-1]["c"])) for i in range(1,len(kl))]
    return sum(tr[-14:])/14 if tr else 0
def macd_calc(c):
    s=[ema(c[:i+1],12)-ema(c[:i+1],26) for i in range(26,len(c))]; return s[-1],ema(s,9)
def get_trend(kl,strict=True):
    c=[k["c"] for k in kl]; e20=ema(c,20); e50=ema(c,50)
    if strict:
        e200=ema(c,200); m,s=macd_calc(c)
        if c[-1]>e20 and e20>e50 and c[-1]>e200 and m>s: return "BUY"
        if c[-1]<e20 and e20<e50 and c[-1]<e200 and m<s: return "SELL"
    else:
        if c[-1]>e20 and e20>e50: return "BUY"
        if c[-1]<e20 and e20<e50: return "SELL"
    return "NEUTRAL"
def chart(kl): return "".join("🟩" if k["c"]>k["o"] else "🟥" if k["c"]<k["o"] else "🟨" for k in kl[-10:])
def analyze(symbol):
    try:
        a=get_klines(symbol,"15m"); b=get_klines(symbol,"4h")
        if len(a)<90 or len(b)<70: return None,"data"
        k15,k4h=a[:-1],b[:-1]; t4=get_trend(k4h,True)
        if t4=="NEUTRAL": return None,"4H"
        t15=get_trend(k15,False)
        if t15!=t4: return None,"15M"
        d=t4; c15=[k["c"] for k in k15]; c4=[k["c"] for k in k4h]; h=[k["h"] for k in k15]; l=[k["l"] for k in k15]
        rs=rsi_series(c15); r15,r4=rs[-1],rsi_series(c4)[-1]
        if d=="BUY" and not (38<=r15<=62 and 42<=r4<=68 and rs[-1]>=rs[-3]): return None,"RSI"
        if d=="SELL" and not (38<=r15<=62 and 32<=r4<=58 and rs[-1]<=rs[-3]): return None,"RSI"
        ph=max(h[-13:-1]); pl=min(l[-13:-1]); curr=c15[-1]
        sweep=(l[-2]<pl and curr>pl) if d=="BUY" else (h[-2]>ph and curr<ph)
        bos=curr>ph if d=="BUY" else curr<pl
        if not (sweep or bos): return None,"SweepBOS"
        atr=atr_calc(k15); e20=ema(c15,20)
        if atr and abs(curr-e20)>1.5*atr: return None,"ChaseEMA"
        fvg=(l[-1]>h[-3]) if d=="BUY" else (h[-1]<l[-3])
        vol=[k["v"] for k in k15]; avg=sma(vol,20)
        if vol[-1]<avg*1.0: return None,"Volume"
        adx=adx_calc(k15)
        if adx<16 or adx_calc(k4h)<15: return None,"ADX"
        score=4+(1 if fvg else 0)+(1 if vol[-1]>avg*1.2 else 0)+(1 if adx>22 else 0)+(1 if 42<r15<58 else 0)
        if score<5: return None,"Score"
        price=get_price(symbol) or curr
        meme=any(x in symbol for x in ["PEPE","BONK","FLOKI","WIF","SHIB","BOME","POPCAT"]); maxsl=0.035 if meme else 0.025
        if d=="BUY":
            sl=min(l[-11:-1])-atr*0.5; pct=(price-sl)/price
            sl=price*(1-maxsl) if pct>maxsl else price*(1-0.004) if pct<0.004 else sl; risk=price-sl
            tp1,tp2,tp3=price+risk*1.2,price+risk*2,price+risk*3
        else:
            sl=max(h[-11:-1])+atr*0.5; pct=(sl-price)/price
            sl=price*(1+maxsl) if pct>maxsl else price*(1+0.004) if pct<0.004 else sl; risk=sl-price
            tp1,tp2,tp3=price-risk*1.2,price-risk*2,price-risk*3
        return {"symbol":symbol,"real_symbol":fix_symbol(symbol),"dir":d,"entry":price,"sl":sl,"tp1":tp1,"tp2":tp2,"tp3":tp3,"rsi15":r15,"rsi4h":r4,"adx":adx,"score":score,"conf":min(92,72+score*2),"trend15":t15,"trend4h":t4,"chart15":chart(k15),"chart4h":chart(k4h),"pattern":("Sweep" if sweep else "BOS")+(" + FVG" if fvg else ""),"sl_pct":abs(price-sl)/price,"vol":vol[-1]/avg if avg else 1,"ema_dist":abs(curr-e20)/atr if atr else 0,"candle_t":k15[-1]["t"]},"OK"
    except Exception as e: print(symbol,e); return None,"error"
def kb(active=None):
    daily=get_daily()
    if active and active.get("status")=="OPEN":
        return InlineKeyboardMarkup([[InlineKeyboardButton(f'🟢 {active["dir"]} {active["real_symbol"]}',callback_data="MON")],[InlineKeyboardButton('👀 MONITOR',callback_data="MON"),InlineKeyboardButton('❌ Close Real',callback_data="CLS")]])
    pend=get_pending(); btns=[]
    if pend: btns.append([InlineKeyboardButton(f'⏳ PENDING {pend["real_symbol"]} {pend["dir"]}',callback_data="SHOW_PENDING")])
    btns.append([InlineKeyboardButton('⚡ SCAN 80 15M+4H 🔥',callback_data="SCAN")])
    btns.append([InlineKeyboardButton(f'📊 {daily["wins"]}W/{daily["losses"]}L',callback_data="DAILY"),InlineKeyboardButton('🔄 RESET',callback_data="RESET")])
    return InlineKeyboardMarkup(btns)
async def setup_menu(a):
    try: await a.bot.set_my_commands([BotCommand("start","🚀 V99.1"),BotCommand("scan","⚡ SCAN"),BotCommand("monitor","👀 MONITOR"),BotCommand("daily","📊 DAILY"),BotCommand("reset","🔄 RESET")])
    except: pass
def send_msg(cid,text,markup=None):
    p={"chat_id":cid,"text":text}
    if markup: p["reply_markup"]=markup.to_dict()
    requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",json=p,timeout=10,proxies=PROXIES)
def scan_market():
    syms=get_real_alt_futures(); reasons={}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex: res=list(ex.map(analyze,syms))
    raws=[]
    for item,reason in res:
        reasons[reason]=reasons.get(reason,0)+1
        if item: raws.append(item)
    raws.sort(key=lambda x:(x['score'],x['vol']),reverse=True); return syms,raws,reasons
def send_signal(cid,best,bal,auto=False):
    key=f"{best['symbol']}_{best['dir']}_{best['candle_t']}"
    if load_json(ALERT_FILE,{}).get("key")==key: return False
    save_json(ALERT_FILE,{"key":key}); set_pending(best)
    paper=load_json(PAPER_FILE,{"count":0,"wins":0,"losses":0,"open":None})
    if not paper.get("open"):
        paper["open"]=best; save_json(PAPER_FILE,paper)
    mk=InlineKeyboardMarkup([[InlineKeyboardButton(f'✅ YES 3x {best["real_symbol"]}',callback_data=f'YES_{best["symbol"]}_{best["dir"]}'),InlineKeyboardButton('😑💤 NO SKIP',callback_data='NO')]])
    send_msg(cid,f"{'🤖 AUTO! ' if auto else ''}💎 V99.1 PAPER {paper['count']+1}/3 Score {best['score']}/8\n\n💱 {best['real_symbol']} {best['dir']} VOL x{best['vol']:.1f}\n🕯️ {best['pattern']} closed 15M | EMA dist {best['ema_dist']:.1f} ATR\n🎯 Entry {fmt(best['entry'])}\n🛡️ SL {best['sl_pct']*100:.2f}% {fmt(best['sl'])}\n💰 TP1 {fmt(best['tp1'])} TP2 {fmt(best['tp2'])} TP3 {fmt(best['tp3'])}\n\n15M {best['chart15']} RSI {best['rsi15']:.0f} {best['trend15']} ✅\n4H {best['chart4h']} RSI {best['rsi4h']:.0f} {best['trend4h']} ✅\nADX {best['adx']:.0f} Bal ${bal:.2f}\n\nPaper test first, no rush real money.",mk); return True
def check_paper(cid):
    paper=load_json(PAPER_FILE,{"count":0,"wins":0,"losses":0,"open":None}); o=paper.get("open")
    if not o: return
    price=get_price(o["symbol"])
    if not price: return
    hit=None
    if o["dir"]=="BUY" and price>=o["tp1"]: hit="TP1 ✅"
    if o["dir"]=="BUY" and price<=o["sl"]: hit="SL ❌"
    if o["dir"]=="SELL" and price<=o["tp1"]: hit="TP1 ✅"
    if o["dir"]=="SELL" and price>=o["sl"]: hit="SL ❌"
    if hit:
        paper["count"]+=1; paper["wins"]+=1 if "TP" in hit else 0; paper["losses"]+=1 if "SL" in hit else 0; paper["open"]=None; save_json(PAPER_FILE,paper); clear_pending()
        send_msg(cid,f"📝 PAPER {paper['count']}/3 DONE: {o['real_symbol']} {o['dir']} {hit}\nEntry {fmt(o['entry'])} Price {fmt(price)}\nRecord: {paper['wins']}W/{paper['losses']}L\n{'🏁 3 signals complete, tell boss make we decide real money.' if paper['count']>=3 else 'Auto monitor dey find next one.'}")
def bg_scan(cid):
    try:
        bal=get_futures_balance(); send_msg(cid,f"⚡ V99.1 Scanning 80...\nAnti-chase: RSI<=62 Vol>=x1.0 EMA<=1.5ATR\nBal ${bal:.2f}")
        syms,raws,reasons=scan_market()
        if not raws:
            send_msg(cid,f"😑 No setup in {len(syms)}.\nFail 4H={reasons.get('4H',0)} 15M={reasons.get('15M',0)} RSI={reasons.get('RSI',0)} SweepBOS={reasons.get('SweepBOS',0)} Chase={reasons.get('ChaseEMA',0)} Vol={reasons.get('Volume',0)} ADX={reasons.get('ADX',0)}\n🤖 Auto dey watch."); return
        if not send_signal(cid,raws[0],bal): send_msg(cid,"⏳ Same signal don already send, auto dey paper-track am.")
    except Exception as e: print("SCAN",e)
def auto_monitor():
    time.sleep(20); cycle=0
    while True:
        try:
            cid=get_chat(); cycle+=1
            if cid:
                check_paper(cid)
                if cycle%5==0 and not get_pending() and get_active().get("status")!="OPEN":
                    syms,raws,reasons=scan_market(); print("AUTO",len(raws),reasons)
                    if raws: send_signal(cid,raws[0],get_futures_balance(),auto=True)
        except Exception as e: print("AUTO",e)
        time.sleep(60)
async def start(u,c):
    save_chat(u.message.chat.id); p=load_json(PAPER_FILE,{"count":0,"wins":0,"losses":0})
    await u.message.reply_text(f"🧠 SKELLY V99.1 ANTI-CHASE 👑\n💰 ${get_futures_balance():.2f} | Paper {p['count']}/3 {p['wins']}W/{p['losses']}L\n✅ RSI<=62 Vol>=x1.0 EMA<=1.5ATR\n✅ Auto every 5min, paper check every 1min\nPress SCAN ⚡",reply_markup=kb(get_active()))
async def scan_cmd(u,c):
    save_chat(u.message.chat.id); threading.Thread(target=bg_scan,args=(u.message.chat.id,),daemon=True).start(); await u.message.reply_text("⚡ Scanning...")
async def daily_cmd(u,c):
    d=get_daily(); p=load_json(PAPER_FILE,{"count":0,"wins":0,"losses":0})
    await u.message.reply_text(f"📊 Real {d['wins']}W/{d['losses']}L | Paper {p['count']}/3 {p['wins']}W/{p['losses']}L",reply_markup=kb(get_active()))
async def reset_cmd(u,c):
    save_json(DAILY_FILE,{"date":str(date.today()),"wins":0,"losses":0,"trades":0,"pnl":0.0}); save_json(PAPER_FILE,{"count":0,"wins":0,"losses":0,"open":None}); clear_active(); clear_pending()
    await u.message.reply_text("🔄 RESET! Paper back to 0/3",reply_markup=kb())
async def monitor_cmd(u,c):
    p=load_json(PAPER_FILE,{}); o=p.get("open"); act=get_active()
    if act.get("status")=="OPEN":
        price=get_price(act["symbol"]) or act["entry"]; pnl=(price-act["entry"])/act["entry"]*100 if act["dir"]=="BUY" else (act["entry"]-price)/act["entry"]*100
        await u.message.reply_text(f"👀 REAL {act['real_symbol']} {act['dir']} {pnl:.2f}%",reply_markup=kb(act))
    elif o:
        price=get_price(o["symbol"]) or o["entry"]; pnl=(price-o["entry"])/o["entry"]*100 if o["dir"]=="BUY" else (o["entry"]-price)/o["entry"]*100
        await u.message.reply_text(f"📝 PAPER {o['real_symbol']} {o['dir']} {pnl:.2f}%\nEntry {fmt(o['entry'])} Now {fmt(price)} TP1 {fmt(o['tp1'])} SL {fmt(o['sl'])}",reply_markup=kb())
    else: await u.message.reply_text("🤖 Auto dey watch, no paper trade open.",reply_markup=kb())
async def btn_handler(u,c):
    q=u.callback_query; await q.answer(); data=q.data; save_chat(q.message.chat.id)
    if data=="SCAN": threading.Thread(target=bg_scan,args=(q.message.chat.id,),daemon=True).start(); await q.message.reply_text("⚡ Scanning..."); return
    if data=="NO": clear_pending(); await q.message.reply_text("😑 Skipped real, paper tracking continue.",reply_markup=kb()); return
    if data=="RESET": await reset_cmd(q,c); return
    if data=="DAILY": await daily_cmd(q,c); return
    if data=="MON": await monitor_cmd(q,c); return
    if data=="SHOW_PENDING":
        p=get_pending()
        await q.message.reply_text(f"⏳ {p['real_symbol']} {p['dir']} Entry {fmt(p['entry'])} TP1 {fmt(p['tp1'])} SL {fmt(p['sl'])}" if p else "No pending"); return
    if data=="CLS":
        act=get_active()
        if act.get("status")=="OPEN": await q.message.reply_text(str(close_real_position(act["real_symbol"]))[:300])
        clear_active(); clear_pending(); await q.message.reply_text("Closed.",reply_markup=kb()); return
    if data.startswith("YES_"):
        _,symbol,direction=data.split("_"); pend=get_pending(); bal=get_futures_balance()
        if not pend: await q.message.reply_text("No pending, scan again."); return
        if bal<=0: await q.message.reply_text("⚠️ Bal $0. Paper test first boss, 3 signals before real money."); return
        res,qty,usdt,rs=place_real_trade(symbol,direction,pend['entry'],pend['sl'],pend['tp1'],bal)
        if res and isinstance(res,dict) and res.get("orderId"):
            set_active({"status":"OPEN","symbol":symbol,"real_symbol":rs,"dir":direction,"entry":pend['entry'],"sl":pend['sl'],"tp1":pend['tp1'],"qty":qty,"usdt":usdt,"time":str(datetime.now())})
            await q.message.reply_text(f"✅ REAL {rs} {direction} Qty {qty} ${usdt}",reply_markup=kb(get_active()))
        else: await q.message.reply_text(f"⚠️ {str(res)[:400]}",reply_markup=kb())
        clear_pending(); return
def run_flask(): app.run(host="0.0.0.0",port=PORT)
def run_bot():
    a=ApplicationBuilder().token(BOT_TOKEN).post_init(setup_menu).build()
    for cmd,fn in [("start",start),("scan",scan_cmd),("monitor",monitor_cmd),("daily",daily_cmd),("reset",reset_cmd)]: a.add_handler(CommandHandler(cmd,fn))
    a.add_handler(CallbackQueryHandler(btn_handler)); print("V99.1 LIVE"); a.run_polling(drop_pending_updates=True)
if __name__=="__main__":
    threading.Thread(target=run_flask,daemon=True).start(); threading.Thread(target=auto_monitor,daemon=True).start(); run_bot()
