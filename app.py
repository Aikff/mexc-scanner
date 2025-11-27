import time
import threading
import ccxt
import pandas as pd
import pandas_ta as ta
from flask import Flask, render_template, jsonify

# --- MÜHENDİSLİK NOTU: GLOBAL STATE YÖNETİMİ ---
# Veritabanı kullanmadan RAM üzerinde veri tutuyoruz (In-Memory Database mantığı).
# Bu yöntem çok hızlıdır ancak sunucu yeniden başlarsa veriler sıfırlanır.
SCAN_DATA = {
    "MA120": {"1h": [], "4h": [], "12h": []},
    "EMA25": {"1h": [], "4h": [], "12h": []},
    "EMA50": {"1h": [], "4h": [], "12h": []}
}

LAST_UPDATE = "Henüz taranmadı"
IS_SCANNING = False

app = Flask(__name__)

# MEXC Bağlantısı (API Key gerekmez, sadece public veri)
exchange = ccxt.mexc({
    'options': {'defaultType': 'swap'}, # Futures (Vadeli) piyasa
    'enableRateLimit': True
})

def get_active_symbols():
    """MEXC Futures'daki USDT paritelerini çeker."""
    try:
        markets = exchange.load_markets()
        return [s for s in markets if s.endswith(':USDT')]
    except Exception as e:
        print(f"Sembol listesi alınamadı: {e}")
        return []

def calculate_indicators(df):
    """
    Teknik Analiz Motoru:
    Verilen mum verilerine (DataFrame) indikatörleri ekler.
    """
    try:
        df['MA_120'] = ta.sma(df['close'], length=120)
        df['EMA_25'] = ta.ema(df['close'], length=25)
        df['EMA_50'] = ta.ema(df['close'], length=50)
        return df
    except:
        return df

def check_crossover(df, indicator_col):
    """
    Kesişim Tespit Algoritması:
    Canlı mum (stabil olmayan) yerine kapanmış son muma bakar.
    """
    try:
        if len(df) < 130: return None

        # Index -2: Son kapanmış mum (Güvenilir Veri)
        # Index -3: Ondan önceki mum (Trend değişimi tespiti için)
        
        curr_price = df['close'].iloc[-2]
        curr_ind = df[indicator_col].iloc[-2]
        
        prev_price = df['close'].iloc[-3]
        prev_ind = df[indicator_col].iloc[-3]

        # GOLDEN CROSS (Alttan Yukarı Kesişim)
        if prev_price < prev_ind and curr_price > curr_ind:
            return "LONG 🟢"
        
        # DEATH CROSS (Üstten Aşağı Kesişim)
        elif prev_price > prev_ind and curr_price < curr_ind:
            return "SHORT 🔴"
        
        return None
    except:
        return None

def background_scanner():
    """
    ARKA PLAN İŞÇİSİ (WORKER THREAD)
    Web sitesinden bağımsız olarak sonsuz döngüde çalışır ve veriyi günceller.
    """
    global SCAN_DATA, LAST_UPDATE, IS_SCANNING
    
    print("--- WORKER BAŞLATILDI ---")
    
    while True:
        try:
            IS_SCANNING = True
            symbols = get_active_symbols()
            
            # Geçici bellek (yazma çakışmasını önlemek için)
            temp_data = {
                "MA120": {"1h": [], "4h": [], "12h": []},
                "EMA25": {"1h": [], "4h": [], "12h": []},
                "EMA50": {"1h": [], "4h": [], "12h": []}
            }

            timeframes = ['1h', '4h', '12h']
            
            # İlk 100 popüler coini tara (API Limitleri için sınırlandırıldı)
            target_symbols = symbols[:150] 
            
            for idx, symbol in enumerate(target_symbols):
                clean_symbol = symbol.split(':')[0]
                
                # Render loglarında ilerlemeyi görmek için
                if idx % 10 == 0:
                    print(f"Tarama Durumu: {idx}/{len(target_symbols)}", flush=True)

                for tf in timeframes:
                    try:
                        bars = exchange.fetch_ohlcv(symbol, timeframe=tf, limit=150)
                        if not bars: continue

                        df = pd.DataFrame(bars, columns=['t', 'o', 'h', 'l', 'c', 'v'])
                        df = calculate_indicators(df)
                        
                        # Tek tek indikatör kontrolü
                        # MA 120
                        sig_120 = check_crossover(df, 'MA_120')
                        if sig_120:
                            temp_data["MA120"][tf].append({
                                "symbol": clean_symbol, "price": df['close'].iloc[-2], "signal": sig_120
                            })
                        
                        # EMA 25
                        sig_25 = check_crossover(df, 'EMA_25')
                        if sig_25:
                            temp_data["EMA25"][tf].append({
                                "symbol": clean_symbol, "price": df['close'].iloc[-2], "signal": sig_25
                            })

                        # EMA 50
                        sig_50 = check_crossover(df, 'EMA_50')
                        if sig_50:
                            temp_data["EMA50"][tf].append({
                                "symbol": clean_symbol, "price": df['close'].iloc[-2], "signal": sig_50
                            })
                        
                        # API'yi boğmamak için kısa uyku
                        time.sleep(0.15) 

                    except Exception:
                        continue
            
            # Tarama bitince Global veriyi güncelle
            SCAN_DATA = temp_data
            LAST_UPDATE = time.strftime("%H:%M:%S")
            print(f"--- GÜNCELLEME TAMAMLANDI: {LAST_UPDATE} ---")
            IS_SCANNING = False
            
            # Bir sonraki tarama için 5 dakika bekle
            time.sleep(300)

        except Exception as e:
            print(f"Ana Döngü Hatası: {e}")
            time.sleep(60) # Hata olursa 1 dk bekle devam et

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

# --- THREAD BAŞLATMA MANTIĞI (PRODUCTION İÇİN KRİTİK) ---
# Gunicorn uygulamayı import ettiğinde bu kod bloğu çalışır.
# Thread'in daha önce başlayıp başlamadığını kontrol ederiz.

def start_background_thread():
    # Zaten çalışan 'ScannerWorker' adında bir thread var mı?
    for t in threading.enumerate():
        if t.name == "ScannerWorker":
            return # Zaten çalışıyor, yenisini başlatma

    # Yoksa başlat
    t = threading.Thread(target=background_scanner, name="ScannerWorker", daemon=True)
    t.start()

# Bu fonksiyon, dosya import edildiği an çalışır (Gunicorn çalıştırınca)
start_background_thread()

if __name__ == '__main__':
    # Local test ortamı
    app.run(debug=True, port=5000, use_reloader=False)