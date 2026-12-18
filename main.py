import os, threading, requests, time, json, urllib.parse, hmac, hashlib, math, concurrent.futures
from flask import Flask
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler
from datetime import date, datetime

BOT_TOKEN = os.getenv("BOT_TOKEN","").strip()
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY","").strip()
BINANCE_API_SECRET = os.getenv("BINANCE_API_SECRET","").strip()
BINANCE_SECRET = BINANCE_API_SECRET or os.getenv("BINANCE_SECRET","").strip()
PORT = int(os.getenv("PORT","10000"))
BINANCE_PROXY = os.getenv("BINANCE_PROXY","").strip()

app = Flask(__name__)
DATA_DIR = "/data" if os.path.exists("/data") else "/tmp"
ACTIVE_FILE = f"{DATA_DIR}/active.json"; DAILY_FILE = f"{DATA_DIR}/daily.json"
CHAT_FILE = f"{DATA_DIR}/chat.json"; PENDING_FILE = f"{DATA_DIR}/pending.json"
ALERT_FILE = f"{DATA_DIR}/last_alert.json"
CACHE = {}; LOCK = threading.Lock(); CACHE_LOCK = threading.Lock()
HEADERS = {"User-Agent":"SKELLY-V99-15M-4H"}
PROXIES = {"http": BINANCE_PROXY, "https": BINANCE_PROXY} if BINANCE_PROXY else None
EXCHANGE_CACHE = {"time":0,"data":None}
SYMBOL_FIX = {"PEPEUSDT":"1000PEPEUSDT","FLOKIUSDT":"1000FLOKIUSDT","BONKUSDT":"1000BONKUSDT","SHIBUSDT":"1000SHIBUSDT","RATSUSDT":"1000RATSUSDT","SATSUSDT":"1000SATSUSDT","LUNCUSDT":"1000LUNCUSDT","XECUSDT":"1000XECUSDT"}
def fix_symbol(sym): return SYMBOL_FIX.get(sym, sym)

def binance_signed_request(method, endpoint, params=None):
    if not BINANCE_API_KEY or not BINANCE_SECRET: return None
    try:
        p = dict(params or {}); p['timestamp'] = int(time.time()*1000); p['recvWindow'] = 10000
        query = urllib.parse.urlencode(p)
        sig = hmac.new(BINANCE_SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
        r = requests.request(method, f"https://fapi.binance.com{endpoint}?{query}&signature={sig}", headers={"X-MBX-APIKEY": BINANCE_API_KEY}, proxies=PROXIES, timeout=10)
        print(f"Binance {endpoint} {r.status_code} {r.text[:300]}")
        return r.json() if r.status_code == 200 else {"error": r.text, "code": r.status_code}
    except Exception as e: return {"error": str(e)}

def get_futures_balance():
    data = binance_signed_request("GET", "/fapi/v2/balance")
    if isinstance(data, list):
        for b in data:
            if b.get('asset') == 'USDT':
                try: return float(b.get('balance',0))
                except: pass
    return 0.0

def get_exchange_info():
    if EXCHANGE_CACHE["data"] and time.time()-EXCHANGE_CACHE["time"] < 3600: return EXCHANGE_CACHE["data"]
    try:
        r = requests.get("https://fapi.binance.com/fapi/v1/exchangeInfo", headers=HEADERS, timeout=10, proxies=PROXIES).json()
        EXCHANGE_CACHE["data"] = r; EXCHANGE_CACHE["time"] = time.time(); return r
    except: return EXCHANGE_CACHE["data"] or {}

def get_symbol_filters(symbol):
    symbol = fix_symbol(symbol); min_qty, step, tick = 1.0, 1.0, 0.0000001
    for s in get_exchange_info().get('symbols',[]):
        if s['symbol'] == symbol:
            for f in s['filters']:
                if f['filterType'] == 'LOT_SIZE': min_qty, step = float(f['minQty']), float(f['stepSize'])
                if f['filterType'] == 'PRICE_FILTER': tick = float(f['tickSize'])
    return min_qty, step, tick

def round_price(price, tick):
    precision = int(round(-math.log10(tick),0)) if tick < 1 else 0
    return round(price, max(0,precision))

def place_order(symbol, side, order_type, quantity=None, stop_price=None, reduce_only=False):
    symbol = fix_symbol(symbol); params = {"symbol": symbol, "side": side, "type": order_type}
    if quantity is not None: params["quantity"] = quantity
    if stop_price is not None:
        _,_,tick = get_symbol_filters(symbol); params["stopPrice"] = round_price(stop_price, tick)
    if reduce_only: params["reduceOnly"] = "true"
    return binance_signed_request("POST", "/fapi/v1/order", params)

def place_real_trade(symbol, direction, entry_price, sl, tp1, bal):
    try:
        real_symbol = fix_symbol(symbol)
        binance_signed_request("POST", "/fapi/v1/leverage", {"symbol": real_symbol, "leverage": 3})
        min_qty, step, _ = get_symbol_filters(real_symbol)
        usdt_to_use = min(15.0, max(3.0, round(bal * 0.005 * 3, 2))) if bal >= 20 else max(1.0, round(bal * 0.45, 2))
        qty = math.floor((usdt_to_use * 3 / entry_price) / step) * step
        precision = int(round(-math.log10(step),0)) if step < 1 else 0
        qty = round(qty, max(0,precision))
        if qty < min_qty: qty = min_qty
        side = "BUY" if direction == "BUY" else "SELL"; close_side = "SELL" if direction == "BUY" else "BUY"
        result = place_order(real_symbol, side, "MARKET", quantity=qty)
        if result and isinstance(result,dict) and result.get("orderId"):
            time.sleep(0.6)
            print("SL:", place_order(real_symbol, close_side, "STOP_MARKET", quantity=qty, stop_price=sl, reduce_only=True))
            print("TP1:", place_order(real_symbol, close_side, "TAKE_PROFIT_MARKET", quantity=qty, stop_price=tp1, reduce_only=True))
        return result, qty, usdt_to_use, real_symbol
    except Exception as e: return {"error": str(e)}, 0, 0, symbol

def close_real_position(symbol):
    real_symbol = fix_symbol(symbol)
    data = binance_signed_request("GET", "/fapi/v2/positionRisk", {"symbol": real_symbol})
    if isinstance(data, list):
        for p in data:
            amt = float(p.get("positionAmt",0))
            if amt != 0: return place_order(real_symbol, "SELL" if amt > 0 else "BUY", "MARKET", quantity=abs(amt), reduce_only=True)
    return {"error":"No open position found on Binance"}

def get_real_alt_futures():
    try:
        ex = get_exchange_info()
        perp = [s['symbol'] for s in ex.get('symbols',[]) if s.get('status')=='TRADING' and s.get('contractType')=='PERPETUAL' and s.get('quoteAsset')=='USDT' and 'BULL' not in s['symbol'] and 'BEAR' not in s['symbol']]
        t24 = requests.get("https://fapi.binance.com/fapi/v1/ticker/24hr", headers=HEADERS, timeout=10, proxies=PROXIES).json()
        t24 = [x for x in t24 if x['symbol'] in perp]; t24.sort(key=lambda x: float(x.get('quoteVolume',0)), reverse=True)
        top80 = [x['symbol'] for x in t24[:80]]
        return top80 if len(top80) >= 20 else perp[:80]
    except Exception as e:
        print(f"Futures fetch error: {e}")
        return ["BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT","XRPUSDT","DOGEUSDT","AVAXUSDT","LINKUSDT","1000PEPEUSDT","1000FLOKIUSDT","1000BONKUSDT","1000SHIBUSDT","WIFUSDT","ENAUSDT","ARBUSDT","OPUSDT","APTUSDT","SUIUSDT","NEARUSDT","ONDOUSDT"]

def load_json(p,d):
    try:
        if os.path.exists(p):
            with LOCK:
                with open(p,'r') as f: return json.load(f)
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
def save_chat(cid): save_json(CHAT_FILE,{"id":cid})
def get_chat(): return load_json(CHAT_FILE,{}).get("id")

@app.get("/")
def home(): return f"V99 15M+4H AUTO Bal ${get_futures_balance():.2f}",200
@app.get("/health")
def health(): return "OK V99",200

def fmt(v):
    try:
        v=float(v)
        if v>=1: return f"{v:.5f}"
        if v>=0.01: return f"{v:.6f}"
        return f"{v:.8f}".rstrip('0').rstrip('.')
    except: return str(v)

def get_klines(sym, interval="15m"):
    sym = fix_symbol(sym); key=f"{sym}_{interval}"
    with CACHE_LOCK:
        if key in CACHE and time.time()-CACHE[key][0]<40: return CACHE[key][1]
    for base_url in ["https://fapi.binance.com/fapi/v1/klines","https://data-api.binance.vision/api/v3/klines"]:
        try:
            r=requests.get(base_url,params={"symbol":sym,"interval":interval,"limit":200},headers=HEADERS,timeout=7,proxies=PROXIES).json()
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
    kl=get_klines(sym,"15m"); return kl[-1]["c"] if kl else None

def ema(arr,p):
    if len(arr)<p: return sum(arr)/len(arr) if arr else 0
    k=2/(p+1); e=sum(arr[:p])/p
    for x in arr[p:]: e=(x-e)*k+e
    return e
def sma(arr,p): return sum(arr[-p:])/p if len(arr)>=p else sum(arr)/len(arr) if arr else 0
def rsi_series(closes, p=14):
    if len(closes) < p+1: return [50]*len(closes)
    gains=[0]*len(closes); losses=[0]*len(closes)
    for i in range(1,len(closes)):
        d=closes[i]-closes[i-1]; gains[i]=d if d>0 else 0; losses[i]=-d if d<0 else 0
    avg_g=sum(gains[1:p+1])/p; avg_l=sum(losses[1:p+1])/p; rsi=[50]*len(closes)
    for i in range(p, len(closes)):
        if i>p: avg_g=(avg_g*(p-1)+gains[i])/p; avg_l=(avg_l*(p-1)+losses[i])/p
        rsi[i]=75 if avg_l==0 else 100-(100/(1+avg_g/avg_l))
    return rsi
def adx_calc(kl):
    try:
        highs=[k["h"] for k in kl]; lows=[k["l"] for k in kl]; closes=[k["c"] for k in kl]; tr=[]; pdm=[]; mdm=[]
        for i in range(1,len(kl)):
            up=highs[i]-highs[i-1]; dn=lows[i-1]-lows[i]
            pdm.append(up if up>dn and up>0 else 0); mdm.append(dn if dn>up and dn>0 else 0)
            tr.append(max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])))
        atr_v=sum(tr[-14:])/14
        if atr_v==0: return 14
        pdi=100*sum(pdm[-14:])/14/atr_v; mdi=100*sum(mdm[-14:])/14/atr_v
        return max(8,min(65,100*abs(pdi-mdi)/(pdi+mdi))) if pdi+mdi else 14
    except: return 14
def atr_calc(kl,p=14):
    tr=[max(kl[i]["h"]-kl[i]["l"], abs(kl[i]["h"]-kl[i-1]["c"]), abs(kl[i]["l"]-kl[i-1]["c"])) for i in range(1,len(kl))]
    return sum(tr[-p:])/p if tr else 0
def macd_calc(closes):
    if len(closes)<35: return 0,0
    series=[ema(closes[:i+1],12)-ema(closes[:i+1],26) for i in range(26,len(closes))]
    return series[-1], ema(series,9) if series else 0
def get_trend(candles, strict=True):
    if len(candles)<60: return "NEUTRAL"
    c=[k["c"] for k in candles]; e20=ema(c,20); e50=ema(c,50)
    if strict:
        e200=ema(c,200) if len(c)>=200 else e50; macd_line,sig=macd_calc(c)
        if c[-1]>e20 and e20>e50 and c[-1]>e200 and macd_line>sig: return "BUY"
        if c[-1]<e20 and e20<e50 and c[-1]<e200 and macd_line<sig: return "SELL"
    else:
        if c[-1]>e20 and e20>e50: return "BUY"
        if c[-1]<e20 and e20<e50: return "SELL"
    return "NEUTRAL"
def make_chart(klines): return "".join(["🟩" if k["c"]>k["o"] else "🟥" if k["c"]<k["o"] else "🟨" for k in klines[-10:]])

def analyze(symbol):
    try:
        k15_all=get_klines(symbol,"15m"); k4h_all=get_klines(symbol,"4h")
        if len(k15_all)<90 or len(k4h_all)<70: return None, "data"
        k15=k15_all[:-1]; k4h=k4h_all[:-1]  # closed candles only
        trend4h=get_trend(k4h, strict=True)
        if trend4h=="NEUTRAL": return None, "4H"
        trend15=get_trend(k15, strict=False)
        if trend15!=trend4h: return None, "15M"
        direction=trend4h
        c15=[k["c"] for k in k15]; c4h=[k["c"] for k in k4h]; h15=[k["h"] for k in k15]; l15=[k["l"] for k in k15]
        rsi15_s=rsi_series(c15); rsi4h_s=rsi_series(c4h); rsi15, rsi4h=rsi15_s[-1], rsi4h_s[-1]
        if direction=="BUY":
            if not (35 <= rsi15 <= 68 and 40 <= rsi4h <= 70): return None, "RSI"
            if rsi15_s[-1] < rsi15_s[-3]: return None, "RSI"
        else:
            if not (32 <= rsi15 <= 65 and 30 <= rsi4h <= 60): return None, "RSI"
            if rsi15_s[-1] > rsi15_s[-3]: return None, "RSI"
        prev_high=max(h15[-13:-1]); prev_low=min(l15[-13:-1]); curr=c15[-1]
        sweep_bull=l15[-2] < prev_low and curr > prev_low; sweep_bear=h15[-2] > prev_high and curr < prev_high
        bos_bull=curr > prev_high; bos_bear=curr < prev_low
        trigger=(sweep_bull or bos_bull) if direction=="BUY" else (sweep_bear or bos_bear)
        if not trigger: return None, "SweepBOS"
        fvg=(l15[-1] > h15[-3]) if direction=="BUY" else (h15[-1] < l15[-3])
        vol=[k["v"] for k in k15]; avg_vol=sma(vol,20)
        if vol[-1] < avg_vol*0.7: return None, "Volume"
        adx15=adx_calc(k15); adx4h=adx_calc(k4h)
        if adx15<16 or adx4h<15: return None, "ADX"
        score=4 + (1 if fvg else 0) + (1 if vol[-1]>avg_vol else 0) + (1 if adx15>22 else 0) + (1 if 42<rsi15<60 else 0)
        if score<5: return None, "Score"
        price=get_price(symbol) or curr; atr=atr_calc(k15)
        is_meme=any(x in symbol for x in ["1000PEPE","1000BONK","1000FLOKI","PEPE","WIF","FLOKI","SHIB","BOME","POPCAT"])
        max_sl=0.035 if is_meme else 0.025; min_sl=0.004
        if direction=="BUY":
            sl=min(l15[-11:-1]) - atr*0.5; pct=(price-sl)/price
            if pct>max_sl: sl=price*(1-max_sl)
            if pct<min_sl: sl=price*(1-min_sl)
            risk=price-sl; tp1,tp2,tp3=price+risk*1.2, price+risk*2.0, price+risk*3.0
        else:
            sl=max(h15[-11:-1]) + atr*0.5; pct=(sl-price)/price
            if pct>max_sl: sl=price*(1+max_sl)
            if pct<min_sl: sl=price*(1+min_sl)
            risk=sl-price; tp1,tp2,tp3=price-risk*1.2, price-risk*2.0, price-risk*3.0
        pattern=("Sweep" if (sweep_bull or sweep_bear) else "BOS") + (" + FVG" if fvg else "")
        return {"symbol":symbol,"real_symbol":fix_symbol(symbol),"dir":direction,"entry":price,"sl":sl,"tp1":tp1,"tp2":tp2,"tp3":tp3,
                "rsi15":rsi15,"rsi4h":rsi4h,"adx":adx15,"score":score,"conf":min(92,72+score*2),"trend15":trend15,"trend4h":trend4h,
                "chart15":make_chart(k15),"chart4h":make_chart(k4h),"pattern":pattern,"sl_pct":abs(price-sl)/price,
                "vol":vol[-1]/avg_vol if avg_vol else 1,"candle_t":k15[-1]["t"]}, "OK"
    except Exception as e:
        print(f"V99 error {symbol}: {e}"); return None, "error"

def kb(active=None):
    daily=get_daily()
    if active and active.get("status")=="OPEN":
        return InlineKeyboardMarkup([[InlineKeyboardButton(f'🟢 {active["dir"]} {active["real_symbol"]} ${active.get("usdt",3)}',callback_data="MON")],[InlineKeyboardButton('👀 MONITOR',callback_data="MON"), InlineKeyboardButton('❌ Close Real',callback_data="CLS")]])
    pend=get_pending(); btns=[]
    if pend: btns.append([InlineKeyboardButton(f'⏳ PENDING {pend.get("real_symbol",pend["symbol"])} {pend["dir"]}',callback_data="SHOW_PENDING")])
    btns.append([InlineKeyboardButton('⚡ SCAN 80 FUTURES 15M+4H 🔥',callback_data="SCAN")])
    btns.append([InlineKeyboardButton(f'📊 {daily["wins"]}W/{daily["losses"]}L ${daily["pnl"]:.2f}',callback_data="DAILY"), InlineKeyboardButton('🔄 RESET',callback_data="RESET")])
    return InlineKeyboardMarkup(btns)

async def setup_menu(app_):
    try: await app_.bot.set_my_commands([BotCommand("start","🚀 V99 AUTO"),BotCommand("scan","⚡ SCAN 80"),BotCommand("monitor","👀 MONITOR"),BotCommand("daily","📊 DAILY"),BotCommand("reset","🔄 RESET")])
    except: pass

def send_msg(chat_id, text, markup=None):
    payload={"chat_id":chat_id,"text":text}
    if markup: payload["reply_markup"]=markup.to_dict()
    requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",json=payload,timeout=10,proxies=PROXIES)

def scan_market():
    syms=get_real_alt_futures(); reasons={}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex: results=list(ex.map(analyze, syms))
    raws=[]
    for item, reason in results:
        reasons[reason]=reasons.get(reason,0)+1
        if item: raws.append(item)
    raws.sort(key=lambda x:(x['score'],x['conf'],x['vol']), reverse=True)
    return syms, raws, reasons

def send_signal(chat_id, best, bal, auto=False):
    set_pending(best)
    mk=InlineKeyboardMarkup([[InlineKeyboardButton(f'✅ YES TRADE 3x {best["real_symbol"]}', callback_data=f'YES_{best["symbol"]}_{best["dir"]}'), InlineKeyboardButton('😑💤 NO SKIP', callback_data='NO')]])
    txt=(f"{'🤖 AUTO ALERT! ' if auto else ''}💎🔥 V99 ENTRY! Score {best['score']}/8\n\n"
         f"💱 {best['real_symbol']} | {best['dir']} | VOL x{best['vol']:.1f}\n🕯️ Pattern: {best['pattern']} (closed 15M candle)\n"
         f"🎯 Entry: {fmt(best['entry'])}\n🛡️ SL {best['sl_pct']*100:.2f}% = {fmt(best['sl'])} Auto!\n"
         f"💰 TP1 = {fmt(best['tp1'])} Auto | TP2 = {fmt(best['tp2'])} | TP3 = {fmt(best['tp3'])}\n\n"
         f"📊 15M: {best['chart15']} RSI {best['rsi15']:.0f} {best['trend15']} ✅\n📊 4H: {best['chart4h']} RSI {best['rsi4h']:.0f} {best['trend4h']} ✅\n\n"
         f"💪 ADX {best['adx']:.0f} | LEV 3x ONLY 🛡️\n💰 Bal ${bal:.2f}\n\n👉 REAL 3x TRADE?")
    send_msg(chat_id, txt, mk)

def bg_scan(chat_id):
    try:
        bal=get_futures_balance(); send_msg(chat_id, f"⚡🔍 V99 Scanning 80 FUTURES...\n📊 Closed 15M + 4H align\nBal ${bal:.2f}")
        syms, raws, reasons = scan_market()
        if not raws:
            send_msg(chat_id, f"😑💤 No setup in {len(syms)}.\nFail: 4H={reasons.get('4H',0)} 15M={reasons.get('15M',0)} RSI={reasons.get('RSI',0)} SweepBOS={reasons.get('SweepBOS',0)} Vol={reasons.get('Volume',0)} ADX={reasons.get('ADX',0)}\n🤖 Auto monitor still dey watch every 5min.\nBal ${bal:.2f}"); return
        send_signal(chat_id, raws[0], bal)
    except Exception as e: print(f"SCAN ERR {e}")

def auto_monitor():
    time.sleep(20)
    while True:
        try:
            chat_id=get_chat()
            if chat_id and not get_pending() and get_active().get("status")!="OPEN":
                syms, raws, reasons = scan_market()
                print(f"AUTO scan {len(syms)} setups={len(raws)} reasons={reasons}")
                if raws:
                    best=raws[0]; key=f"{best['symbol']}_{best['dir']}_{best['candle_t']}"
                    if load_json(ALERT_FILE,{}).get("key") != key:
                        save_json(ALERT_FILE,{"key":key}); send_signal(chat_id, best, get_futures_balance(), auto=True)
        except Exception as e: print(f"AUTO ERR {e}")
        time.sleep(300)

async def start(u,c):
    save_chat(u.message.chat.id); bal=get_futures_balance()
    await u.message.reply_text(f"🧠💎 SKELLY'S V99 AUTO 15M+4H 👑\n💰 Futures ${bal:.2f}\n\n✅ Auto monitor every 5min\n✅ Closed candle only\n✅ 4H + 15M MUST AGREE\n✅ Sweep OR BOS\n\nI go alert you when e align. Press SCAN to check now ⚡", reply_markup=kb(get_active()))
async def scan_cmd(u,c):
    save_chat(u.message.chat.id); threading.Thread(target=bg_scan,args=(u.message.chat.id,),daemon=True).start()
    await u.message.reply_text("⚡ V99 Scanning...")
async def daily_cmd(u,c):
    d=get_daily(); await u.message.reply_text(f"📊 {d['wins']}W/{d['losses']}L ${d['pnl']:.2f}",reply_markup=kb(get_active()))
async def reset_cmd(u,c):
    save_json(DAILY_FILE, {"date":str(date.today()),"wins":0,"losses":0,"trades":0,"pnl":0.0}); clear_active(); clear_pending()
    await u.message.reply_text("🔄 RESET DONE! V99 Ready!", reply_markup=kb(get_active()))
async def monitor_cmd(u,c):
    act=get_active()
    if act.get("status")!="OPEN": await u.message.reply_text("🤖 Auto monitor dey watch. No active trade.",reply_markup=kb()); return
    price=get_price(act["symbol"]) or act["entry"]; entry=act["entry"]
    pnl=(price-entry)/entry*100 if act["dir"]=="BUY" else (entry-price)/entry*100
    await u.message.reply_text(f"👀 {act.get('real_symbol',act['symbol'])} {act['dir']} {pnl:.2f}% (3x = {pnl*3:.2f}%)", reply_markup=kb(act))

async def btn_handler(u,c):
    q=u.callback_query; await q.answer(); data=q.data; save_chat(q.message.chat.id)
    if data=="DAILY":
        d=get_daily(); await q.message.reply_text(f"📊 {d['wins']}W/{d['losses']}L ${d['pnl']:.2f}",reply_markup=kb(get_active())); return
    if data=="RESET":
        save_json(DAILY_FILE, {"date":str(date.today()),"wins":0,"losses":0,"trades":0,"pnl":0.0}); clear_active(); clear_pending()
        await q.message.reply_text("🔄 RESET!", reply_markup=kb(get_active())); return
    if data=="NO":
        clear_pending(); await q.message.reply_text("😑💤 Skipped! Auto monitor continue.", reply_markup=kb(get_active())); return
    if data=="SHOW_PENDING":
        pend=get_pending()
        if not pend: await q.message.reply_text("No pending 😑💤"); return
        mk=InlineKeyboardMarkup([[InlineKeyboardButton(f'✅ YES 3x {pend.get("real_symbol",pend["symbol"])}', callback_data=f'YES_{pend["symbol"]}_{pend["dir"]}'), InlineKeyboardButton('😑💤 NO', callback_data='NO')]])
        await q.message.reply_text(f"⏳ PENDING {pend.get('real_symbol',pend['symbol'])} {pend['dir']} Entry {fmt(pend['entry'])} SL {fmt(pend['sl'])} TP1 {fmt(pend['tp1'])}", reply_markup=mk); return
    if data.startswith("YES_"):
        parts=data.split("_"); symbol=parts[1]; direction=parts[2]; pend=get_pending()
        if not pend: await q.message.reply_text("No pending, scan again!"); return
        bal=get_futures_balance()
        if bal<=0: await q.message.reply_text("⚠️ Balance $0.00. Fund Futures wallet first, or press NO make we paper-test am."); return
        await q.message.reply_text(f"⏳ Placing REAL 3x {fix_symbol(symbol)} {direction}...")
        result, qty, usdt_used, fixed_sym = place_real_trade(symbol, direction, pend['entry'], pend['sl'], pend['tp1'], bal)
        if result and isinstance(result,dict) and result.get("orderId"):
            set_active({"status":"OPEN","symbol":symbol,"real_symbol":fixed_sym,"dir":direction,"entry":pend['entry'],"sl":pend['sl'],"tp1":pend['tp1'],"tp2":pend['tp2'],"tp3":pend['tp3'],"conf":pend['conf'],"qty":qty,"usdt":usdt_used,"orderId":result.get("orderId"),"time":str(datetime.now())})
            await q.message.reply_text(f"✅🔥 REAL 3x V99 TRADE!\n{fixed_sym} {direction} Qty {qty} Used ${usdt_used}\nEntry {fmt(pend['entry'])} SL {fmt(pend['sl'])} TP1 {fmt(pend['tp1'])}", reply_markup=kb(get_active()))
        else:
            err=result.get("error","Unknown") if isinstance(result,dict) else str(result)
            await q.message.reply_text(f"⚠️ Binance Error: {str(err)[:500]}", reply_markup=kb(get_active()))
        clear_pending(); return
    if data=="MON":
        act=get_active()
        if act.get("status")!="OPEN": await q.message.reply_text("🤖 Auto monitor dey watch. No active.",reply_markup=kb()); return
        price=get_price(act.get("real_symbol",act["symbol"])) or act["entry"]; entry=act["entry"]
        pnl=(price-entry)/entry*100 if act["dir"]=="BUY" else (entry-price)/entry*100
        await q.message.reply_text(f"👀 {act.get('real_symbol',act['symbol'])} {act['dir']} {pnl:.2f}% (3x = {pnl*3:.2f}%)",reply_markup=kb(act)); return
    if data=="CLS":
        act=get_active()
        if act.get("status")=="OPEN": await q.message.reply_text(f"❌ Close result: {str(close_real_position(act.get('real_symbol',act['symbol'])))[:300]}")
        clear_active(); clear_pending(); await q.message.reply_text("😑💤 Closed! Auto monitor continue.",reply_markup=kb()); return
    if data=="SCAN":
        threading.Thread(target=bg_scan,args=(q.message.chat.id,),daemon=True).start()
        await q.message.reply_text("⚡ V99 Scanning..."); return

def run_flask(): app.run(host="0.0.0.0",port=PORT)
def run_bot():
    if not BOT_TOKEN: print("BOT_TOKEN missing"); return
    a=ApplicationBuilder().token(BOT_TOKEN).post_init(setup_menu).build()
    a.add_handler(CommandHandler("start",start)); a.add_handler(CommandHandler("scan",scan_cmd))
    a.add_handler(CommandHandler("monitor",monitor_cmd)); a.add_handler(CommandHandler("daily",daily_cmd)); a.add_handler(CommandHandler("reset",reset_cmd))
    a.add_handler(CallbackQueryHandler(btn_handler))
    print("V99 AUTO LIVE"); a.run_polling(drop_pending_updates=True)

if __name__=="__main__":
    threading.Thread(target=run_flask,daemon=True).start()
    threading.Thread(target=auto_monitor,daemon=True).start()
    run_bot()
