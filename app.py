import time
import threading
import ccxt
import pandas as pd
import pandas_ta as ta
from flask import Flask, render_template, jsonify

# --- GLOBAL BELLEK (RAM Database) ---
# Sunucu her başladığında sıfırlanır, worker thread bunu doldurur.
SCAN_DATA = {
    "MA120": {"1h": [], "4h": [], "12h": []},
    "EMA25": {"1h": [], "4h": [], "12h": []},
    "EMA50": {"1h": [], "4h": [], "12h": []}
}

LAST_UPDATE = "Henüz taranmadı"
IS_SCANNING = False

app = Flask(__name__)

# MEXC Bağlantısı (API Key gerekmez - Public Veri)
exchange = ccxt.mexc({
    'options': {'defaultType': 'swap'}, # Futures (Vadeli) piyasa
    'enableRateLimit': True # Kütüphane koruması
})

def get_active_symbols():
    """MEXC Futures USDT paritelerini çeker."""
    try:
        markets = exchange.load_markets()
        return [s for s in markets if s.endswith(':USDT')]
    except Exception as e:
        print(f"Sembol hatası: {e}")
        return []

def calculate_indicators(df):
    """Teknik analiz indikatörlerini hesaplar."""
    try:
        df['MA_120'] = ta.sma(df['close'], length=120)
        df['EMA_25'] = ta.ema(df['close'], length=25)
        df['EMA_50'] = ta.ema(df['close'], length=50)
        return df
    except:
        return df

def check_crossover(df, indicator_col):
    """
    GELİŞMİŞ SİNYAL MOTORU (Time Window Strategy)
    Sadece 'o anki' muma bakmaz. Geriye dönük 5 mumu tarar.
    Böylece tablo boş kalmaz, yakın zamandaki tüm kesişimleri yakalar.
    """
    try:
        if len(df) < 130: return None

        # Döngü: -2 (Son kapanmış mum) ile -7 (5 mum öncesi) arasını tarar.
        # -1 (Canlı mum) dahil edilmez çünkü henüz kapanmamıştır, yanıltabilir.
        for i in range(-2, -7, -1):
            curr_price = df['close'].iloc[i]
            curr_ind = df[indicator_col].iloc[i]
            
            prev_price = df['close'].iloc[i-1]
            prev_ind = df[indicator_col].iloc[i-1]

            # Zaman damgası hesaplama
            mum_once = abs(i) - 2 
            zaman_etiketi = "YENİ 🔥" if mum_once == 0 else f"{mum_once} Mum Önce"

            # GOLDEN CROSS (Fiyat alttan yukarı kesti)
            if prev_price < prev_ind and curr_price > curr_ind:
                return f"LONG 🟢 ({zaman_etiketi})"
            
            # DEATH CROSS (Fiyat üstten aşağı kesti)
            elif prev_price > prev_ind and curr_price < curr_ind:
                return f"SHORT 🔴 ({zaman_etiketi})"
        
        return None
    except:
        return None

def background_scanner():
    """
    ARKA PLAN İŞÇİSİ (WORKER THREAD)
    Sonsuz döngüde piyasayı tarar ve RAM'deki SCAN_DATA'yı günceller.
    """
    global SCAN_DATA, LAST_UPDATE, IS_SCANNING
    
    print("--- WORKER BAŞLATILDI: Tarama Döngüsü Aktif ---")
    
    while True:
        try:
            IS_SCANNING = True
            symbols = get_active_symbols()
            
            # Geçici bellek (Write Buffer)
            temp_data = {
                "MA120": {"1h": [], "4h": [], "12h": []},
                "EMA25": {"1h": [], "4h": [], "12h": []},
                "EMA50": {"1h": [], "4h": [], "12h": []}
            }

            timeframes = ['1h', '4h', '12h']
            # İlk 150 coini tarıyoruz (Performans ve Rate Limit için)
            target_symbols = symbols[:150]

            for idx, symbol in enumerate(target_symbols):
                clean_symbol = symbol.split(':')[0]
                
                # Render Loglarında takibi kolaylaştırmak için
                if idx % 10 == 0:
                    print(f"Tarama İlerlemesi: {idx}/{len(target_symbols)}", flush=True)

                for tf in timeframes:
                    try:
                        # Son 150 mum yeterli
                        bars = exchange.fetch_ohlcv(symbol, timeframe=tf, limit=150)
                        if not bars: continue

                        df = pd.DataFrame(bars, columns=['t', 'o', 'h', 'l', 'c', 'v'])
                        df = calculate_indicators(df)
                        
                        # --- SİNYAL KONTROLLERİ ---
                        
                        # 1. MA 120
                        sig_120 = check_crossover(df, 'MA_120')
                        if sig_120:
                            temp_data["MA120"][tf].append({
                                "symbol": clean_symbol, "price": df['close'].iloc[-2], "signal": sig_120
                            })
                        
                        # 2. EMA 25
                        sig_25 = check_crossover(df, 'EMA_25')
                        if sig_25:
                            temp_data["EMA25"][tf].append({
                                "symbol": clean_symbol, "price": df['close'].iloc[-2], "signal": sig_25
                            })

                        # 3. EMA 50
                        sig_50 = check_crossover(df, 'EMA_50')
                        if sig_50:
                            temp_data["EMA50"][tf].append({
                                "symbol": clean_symbol, "price": df['close'].iloc[-2], "signal": sig_50
                            })
                        
                        # Rate Limit (Sunucuyu yormamak için mikro uyku)
                        time.sleep(0.15)

                    except Exception:
                        continue
            
            # Tarama bitince veriyi ana belleğe yaz (Commit)
            SCAN_DATA = temp_data
            LAST_UPDATE = time.strftime("%H:%M:%S")
            print(f"--- TARAMA BİTTİ. SON GÜNCELLEME: {LAST_UPDATE} ---")
            IS_SCANNING = False
            
            # Bir sonraki tur için 5 dakika bekle
            time.sleep(300)

        except Exception as e:
            print(f"Worker Hatası: {e}")
            time.sleep(60) # Hata olursa 1 dk bekle

# --- FLASK ENDPOINTLERİ ---

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/get_data')
def get_data():
    return jsonify({
        "data": SCAN_DATA,
        "last_update": LAST_UPDATE,
        "is_scanning": IS_SCANNING
    })

# --- WORKER BAŞLATICI (PROD UYUMLU) ---
def start_worker():
    # Thread zaten çalışıyor mu kontrol et (Duplicate önleme)
    for t in threading.enumerate():
        if t.name == "MexcScannerWorker":
            return
    
    t = threading.Thread(target=background_scanner, name="MexcScannerWorker", daemon=True)
    t.start()

# Dosya yüklendiğinde (Gunicorn başlattığında) çalışır
start_worker()

if __name__ == '__main__':
    # Local test
    app.run(debug=True, port=5000, use_reloader=False)
