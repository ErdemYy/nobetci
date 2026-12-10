/*
 * VisionGuard ESP32-CAM - Yerel Telefon Wi-Fi Kurulum Portali (Phase 3D)
 *
 * Hedef adres: http://192.168.4.1 (YALNIZCA VisionGuard-Setup-XXXX WPA2 AP acikken calisir).
 * - Harici CDN / internet baglantisi gerektirmez; tamamen cevrimdisi calisir.
 * - Obsidian Glass gorsel kimligiyle uyumlu hafif tek-sayfa mobil arayuz (PROGMEM).
 * - Yeni ag yazma ve rollback islemleri 8 karakterli Sahip Kurulum Kodu ile yetkilendirilir.
 * - Hicbir parola loglanmaz veya API yanitinda geri dondurulmez.
 */
#pragma once

#include <Arduino.h>
#include <DNSServer.h>
#include <WiFi.h>
#include "wifi_manager.h"

#define SETUP_PORTAL_PORT 80
#define SETUP_DNS_PORT    53

static WiFiServer vgSetupServer(SETUP_PORTAL_PORT);
static DNSServer vgSetupDns;
static bool vgSetupServerRunning = false;

static const char VG_SETUP_HTML[] PROGMEM = R"rawliteral(<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>VisionGuard Wi-Fi Kurulumu</title>
<style>
:root{--bg:#080B10;--card:#101722;--bdr:rgba(255,255,255,.12);--txt:#F5F7FB;--mut:#9BA5B4;--acc:#8CB9FF;--ok:#51D6A4;--wrn:#F2BE72;--dng:#FF7185}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at top,#142034 0,var(--bg) 60%);color:var(--txt);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:16px 14px 36px;min-height:100vh}
.wrap{max-width:480px;margin:0 auto;display:grid;gap:14px}
.card{background:var(--card);border:1px solid var(--bdr);border-radius:20px;padding:16px;box-shadow:0 18px 40px -24px #000}
.hd{display:flex;align-items:center;justify-content:space-between;gap:10px}.brand{font-weight:700;font-size:18px;letter-spacing:-.02em}.brand b{color:var(--acc)}
.bdg{font-size:11.5px;padding:4px 10px;border-radius:99px;background:rgba(140,185,255,.14);color:var(--acc);border:1px solid rgba(140,185,255,.3)}
.bdg.ok{background:rgba(81,214,164,.14);color:var(--ok);border-color:rgba(81,214,164,.35)}.bdg.wrn{background:rgba(242,190,114,.14);color:var(--wrn);border-color:rgba(242,190,114,.35)}
.mut{color:var(--mut);font-size:12.5px;line-height:1.45;margin:6px 0 0}
.note{padding:10px 12px;border-radius:12px;background:rgba(140,185,255,.1);border:1px solid rgba(140,185,255,.25);font-size:12px;line-height:1.45}
.note.wrn{background:rgba(242,190,114,.12);border-color:rgba(242,190,114,.3);color:#FCE3BA}
.note.err{background:rgba(255,113,133,.14);border-color:rgba(255,113,133,.35);color:#FFD1D8}
.note.ok{background:rgba(81,214,164,.14);border-color:rgba(81,214,164,.35);color:#C8F7E5}
label{display:block;font-size:12.5px;font-weight:600;margin:10px 0 5px}
input[type=text],input[type=password]{width:100%;min-height:44px;padding:10px 12px;border-radius:12px;border:1px solid var(--bdr);background:#0A1019;color:var(--txt);font-size:15px}
.pw{display:flex;gap:8px}.pw button{min-width:68px;border-radius:12px;border:1px solid var(--bdr);background:#172131;color:var(--txt);font-size:12.5px}
.btn{width:100%;min-height:46px;border:0;border-radius:14px;font-size:14.5px;font-weight:600;cursor:pointer;margin-top:10px}
.btn.pri{background:linear-gradient(180deg,#5C9BFF,#3377F6);color:#fff}.btn.sec{background:#182232;color:var(--txt);border:1px solid var(--bdr)}
.btn:disabled{opacity:.55}
.nets{display:grid;gap:7px;max-height:220px;overflow:auto;margin-top:8px}
.net{display:flex;align-items:center;justify-content:space-between;padding:10px 12px;border-radius:12px;background:#0B111B;border:1px solid var(--bdr);color:var(--txt);text-align:left;cursor:pointer;font-size:13.5px}
.net.sel{border-color:var(--acc);background:rgba(140,185,255,.12)}.sig{font-size:12px;color:var(--mut)}
.row{display:flex;gap:8px;align-items:center;margin-top:8px;font-size:12.5px;color:var(--mut)}
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <div class="hd"><span class="brand">Vision<b>Guard</b></span><span id="stBdg" class="bdg">Kurulum Modu</span></div>
    <p class="mut" id="devLine">ESP32-CAM Yerel Wi-Fi Kurulum Portali (192.168.4.1)</p>
    <div class="note" style="margin-top:10px">Bu ekran <b>internet bağlantısı olmadan</b> doğrudan ESP32-CAM üzerinden çalışır. Yalnızca <b>2.4 GHz</b> Wi-Fi ağları desteklenir.</div>
  </div>

  <div class="card">
    <div class="hd"><b>Yakındaki 2.4 GHz Ağlar</b><button class="btn sec" style="width:auto;margin:0;min-height:34px;padding:0 12px;font-size:12px" id="scanBtn" onclick="doScan()">Yenile</button></div>
    <div id="netList" class="nets"><div class="mut">Ağlar taranıyor...</div></div>
    <label class="row"><input type="checkbox" id="hidChk" onchange="toggleHid()"> Gizli ağ adı (SSID) elle gir</label>
  </div>

  <div class="card">
    <label for="ssid">Wi-Fi Ağ Adı (SSID)</label>
    <input id="ssid" type="text" maxlength="32" placeholder="2.4 GHz ağ adını seçin veya yazın" autocomplete="off">

    <label for="pass">Wi-Fi Şifresi</label>
    <div class="pw">
      <input id="pass" type="password" maxlength="63" placeholder="Wi-Fi şifresi" autocomplete="off">
      <button type="button" onclick="togglePw()" id="pwBtn">Göster</button>
    </div>

    <label for="pin">Sahip Kurulum Kodu</label>
    <input id="pin" type="text" maxlength="32" placeholder="Sahip kurulum kodunu girin" autocomplete="off">
    <p class="mut">Yetkisiz kişilerin ağ ayarını değiştirmesini engellemek için gereklidir.</p>

    <div id="msgBox" style="margin-top:10px"></div>
    <button class="btn pri" id="applyBtn" onclick="doApply()">Bağlantıyı Test Et ve Kaydet</button>
    <button class="btn sec" id="rbBtn" onclick="doRollback()">Önceki Kayıtlı Ağa Geri Dön</button>
  </div>
</div>
<script>
function showMsg(t,cls){var b=document.getElementById('msgBox');b.innerHTML='<div class="note '+(cls||'')+'">'+t.replace(/</g,'&lt;')+'</div>';}
function togglePw(){var p=document.getElementById('pass'),b=document.getElementById('pwBtn');var s=p.type==='password';p.type=s?'text':'password';b.textContent=s?'Gizle':'Göster';}
function toggleHid(){var h=document.getElementById('hidChk').checked;if(h){document.getElementById('ssid').focus();}}
async function loadInfo(){
  try{
    var r=await fetch('/api/setup/info');var d=await r.json();
    document.getElementById('devLine').textContent='Cihaz: '+d.device_id+' · Kayıtlı: '+(d.saved_ssid||'yok')+' · Kalan süre: '+d.remaining_s+' sn';
    var b=document.getElementById('stBdg');b.textContent=d.state;b.className='bdg '+(d.state==='CONNECTED'?'ok':'wrn');
    if(d.last_error)showMsg('Son deneme: '+d.last_error,'wrn');
  }catch(e){}
}
async function doScan(){
  var lst=document.getElementById('netList'),btn=document.getElementById('scanBtn');
  btn.disabled=true;lst.innerHTML='<div class="mut">Taranıyor...</div>';
  try{
    var r=await fetch('/api/setup/scan');var d=await r.json();
    lst.innerHTML='';
    if(!d.networks||!d.networks.length){lst.innerHTML='<div class="mut">2.4 GHz ağ bulunamadı. iPhone kullanıyorsanız "Uyumluluğu En Üst Düzeye Çıkar" açık olmalı.</div>';return;}
    d.networks.forEach(function(n){
      var el=document.createElement('button');el.type='button';el.className='net';
      el.innerHTML='<span>'+n.ssid.replace(/</g,'&lt;')+'</span><span class="sig">'+n.rssi+' dBm · '+(n.secure?'WPA2':'Açık')+'</span>';
      el.onclick=function(){
        document.querySelectorAll('.net').forEach(function(x){x.classList.remove('sel');});
        el.classList.add('sel');document.getElementById('ssid').value=n.ssid;
      };
      lst.appendChild(el);
    });
  }catch(e){lst.innerHTML='<div class="mut">Tarama başarısız oldu.</div>';}
  finally{btn.disabled=false;}
}
async function pollStatus(){
  for(var i=0;i<20;i++){
    await new Promise(function(r){setTimeout(r,1000);});
    try{
      var r=await fetch('/api/setup/info');var d=await r.json();
      if(d.state==='CONNECTED'){
        showMsg('Bağlantı başarılı! Ağ: '+d.saved_ssid+' · Yeni IP: '+d.ip+'. Kurulum ağı birkaç saniye içinde kapanacak.','ok');
        document.getElementById('stBdg').textContent='BAĞLANDI';document.getElementById('stBdg').className='bdg ok';
        return;
      }
      if(d.state==='SETUP_AP'&&d.last_error){
        showMsg('Bağlantı başarısız: '+d.last_error+'. Önceki ağ ayarınız korundu.','err');
        return;
      }
    }catch(e){return;}
  }
}
async function doApply(){
  var ssid=document.getElementById('ssid').value.trim(),pass=document.getElementById('pass').value,pin=document.getElementById('pin').value.trim();
  if(!ssid){showMsg('Lütfen Wi-Fi ağ adını girin.','err');return;}
  if(!pin){showMsg('Sahip kurulum kodunu girin.','err');return;}
  var btn=document.getElementById('applyBtn');btn.disabled=true;
  showMsg('Yeni ağ bağlantısı test ediliyor (en fazla 15 sn)...','');
  try{
    var body='ssid='+encodeURIComponent(ssid)+'&pass='+encodeURIComponent(pass)+'&pin='+encodeURIComponent(pin);
    var r=await fetch('/api/setup/apply',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:body});
    var d=await r.json();
    if(!r.ok||!d.ok){showMsg(d.error||'İşlem reddedildi','err');btn.disabled=false;return;}
    await pollStatus();
  }catch(e){showMsg('İstek gönderilemedi; bağlantıyı kontrol edin.','err');}
  finally{btn.disabled=false;}
}
async function doRollback(){
  var pin=document.getElementById('pin').value.trim();
  if(!pin){showMsg('Geri dönmek için sahip kurulum kodunu girin.','err');return;}
  try{
    var r=await fetch('/api/setup/rollback',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'pin='+encodeURIComponent(pin)});
    var d=await r.json();
    if(!r.ok||!d.ok){showMsg(d.error||'Geri dönüş reddedildi','err');return;}
    showMsg('Önceki kayıtlı ağa dönülüyor; kurulum ağı kapanıyor.','ok');
  }catch(e){showMsg('Bağlantı kesildi (önceki ağa geçiliyor).','ok');}
}
loadInfo();doScan();
</script>
</body>
</html>
)rawliteral";

static String vgUrlDecode(const String &in) {
  String out;
  out.reserve(in.length());
  for (size_t i = 0; i < in.length(); i++) {
    char c = in[i];
    if (c == '+') {
      out += ' ';
    } else if (c == '%' && i + 2 < in.length()) {
      auto hexVal = [](char h) -> int {
        if (h >= '0' && h <= '9') return h - '0';
        if (h >= 'a' && h <= 'f') return h - 'a' + 10;
        if (h >= 'A' && h <= 'F') return h - 'A' + 10;
        return -1;
      };
      int hi = hexVal(in[i + 1]), lo = hexVal(in[i + 2]);
      if (hi >= 0 && lo >= 0) {
        out += (char)((hi << 4) | lo);
        i += 2;
      } else {
        out += c;
      }
    } else {
      out += c;
    }
  }
  return out;
}

static String vgFormField(const String &body, const char *key) {
  String kEq = String(key) + "=";
  int start = 0;
  while (start < (int)body.length()) {
    int amp = body.indexOf('&', start);
    String pair = (amp < 0) ? body.substring(start) : body.substring(start, amp);
    if (pair.startsWith(kEq)) {
      return vgUrlDecode(pair.substring(kEq.length()));
    }
    if (amp < 0) break;
    start = amp + 1;
  }
  return "";
}

static String vgJsonEscape(const String &s) {
  String out;
  out.reserve(s.length() + 4);
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '"' || c == '\\') { out += '\\'; out += c; }
    else if ((uint8_t)c >= 0x20) { out += c; }
  }
  return out;
}

static void vgPortalReply(WiFiClient &c, int code, const char *ctype, const String &body) {
  const char *reason = (code == 200) ? "OK" : (code == 400 ? "Bad Request" : (code == 403 ? "Forbidden" : "Not Found"));
  c.printf("HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %u\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
           code, reason, ctype, (unsigned)body.length());
  c.print(body);
}

static void vgHandleSetupClient(WiFiClient &c, uint32_t nowMs) {
  c.setTimeout(1);
  uint32_t t0 = millis();
  while (c.connected() && !c.available() && (millis() - t0) < 400UL) delay(2);
  if (!c.available()) return;

  String reqLine = c.readStringUntil('\n');
  reqLine.trim();
  String hostHdr = "";
  int contentLen = 0;
  int lines = 0;
  while (c.connected() && (millis() - t0) < 600UL && lines++ < 32) {
    String h = c.readStringUntil('\n');
    h.trim();
    if (h.length() == 0) break;
    if (h.startsWith("Content-Length:") || h.startsWith("content-length:")) {
      contentLen = h.substring(15).toInt();
    } else if (h.startsWith("Host:") || h.startsWith("host:")) {
      hostHdr = h.substring(5);
      hostHdr.trim();
    }
  }
  // iPhone/Android Captive Portal otomatik yonlendirmesi:
  // Baska bir domain'e (captive.apple.com, connectivitycheck.gstatic.com vb.) gelen GET isteklerini 192.168.4.1'e yonlendir
  if (reqLine.startsWith("GET ") && hostHdr.length() > 0 && !hostHdr.startsWith("192.168.4.1")) {
    c.print("HTTP/1.1 302 Found\r\nLocation: http://192.168.4.1/\r\nCache-Control: no-store\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    return;
  }
  if (contentLen < 0 || contentLen > 512) {
    vgPortalReply(c, 400, "application/json", "{\"ok\":false,\"error\":\"istek cok buyuk\"}");
    return;
  }
  String body = "";
  if (contentLen > 0) {
    body.reserve(contentLen);
    uint32_t bt = millis();
    while ((int)body.length() < contentLen && (millis() - bt) < 600UL) {
      while (c.available() && (int)body.length() < contentLen) body += (char)c.read();
      delay(1);
    }
  }

  if (reqLine.startsWith("GET / ") || reqLine.startsWith("GET /index")) {
    size_t htmlLen = strlen_P(VG_SETUP_HTML);
    c.printf("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: %u\r\n"
             "Cache-Control: no-store\r\nConnection: close\r\n\r\n", (unsigned)htmlLen);
    c.print(FPSTR(VG_SETUP_HTML));
    return;
  }

  if (reqLine.startsWith("GET /api/setup/info")) {
    String ipStr = (WiFi.status() == WL_CONNECTED) ? WiFi.localIP().toString() : "";
    String j = "{\"device_id\":\"" + vgDeviceId + "\",\"ap_ssid\":\"" + vgSetupApSsid +
               "\",\"state\":\"" + String(vgWifiStateName(vgWifiState)) +
               "\",\"saved_ssid\":\"" + vgJsonEscape(vgPrimSsid) +
               "\",\"prev_ssid\":\"" + vgJsonEscape(vgPrevSsid) +
               "\",\"ip\":\"" + ipStr +
               "\",\"remaining_s\":" + String(wifiMgrSetupRemainingSec(nowMs)) +
               ",\"last_error\":\"" + vgJsonEscape(vgLastWifiError) + "\"}";
    vgPortalReply(c, 200, "application/json", j);
    return;
  }

  if (reqLine.startsWith("GET /api/setup/scan")) {
    int n = WiFi.scanNetworks(false, false);
    String j = "{\"networks\":[";
    int added = 0;
    for (int i = 0; i < n && added < 15; i++) {
      String ss = WiFi.SSID(i);
      if (ss.length() == 0 || ss == vgSetupApSsid) continue;
      if (added > 0) j += ",";
      j += "{\"ssid\":\"" + vgJsonEscape(ss) + "\",\"rssi\":" + String(WiFi.RSSI(i)) +
           ",\"ch\":" + String(WiFi.channel(i)) +
           ",\"secure\":" + String(WiFi.encryptionType(i) != WIFI_AUTH_OPEN ? "true" : "false") + "}";
      added++;
    }
    WiFi.scanDelete();
    j += "]}";
    vgPortalReply(c, 200, "application/json", j);
    return;
  }

  if (reqLine.startsWith("POST /api/setup/apply")) {
    String pin = vgFormField(body, "pin");
    String err;
    if (!vgVerifyOwnerPin(pin, nowMs, err)) {
      vgPortalReply(c, 403, "application/json", "{\"ok\":false,\"error\":\"" + vgJsonEscape(err) + "\"}");
      return;
    }
    String ssid = vgFormField(body, "ssid");
    String pass = vgFormField(body, "pass");
    ssid.trim();
    if (!wifiMgrRequestApply(ssid, pass, nowMs)) {
      vgPortalReply(c, 400, "application/json", "{\"ok\":false,\"error\":\"Gecersiz SSID veya parola uzunlugu\"}");
      return;
    }
    vgPortalReply(c, 200, "application/json", "{\"ok\":true,\"state\":\"APPLYING_CREDENTIALS\"}");
    return;
  }

  if (reqLine.startsWith("POST /api/setup/rollback")) {
    String pin = vgFormField(body, "pin");
    String err;
    if (!vgVerifyOwnerPin(pin, nowMs, err)) {
      vgPortalReply(c, 403, "application/json", "{\"ok\":false,\"error\":\"" + vgJsonEscape(err) + "\"}");
      return;
    }
    vgPortalReply(c, 200, "application/json", "{\"ok\":true,\"state\":\"ROLLBACK\"}");
    c.flush();
    delay(80);
    wifiMgrRequestRollback(millis());
    return;
  }

  // Captive portal yonlendirmesi (yalniz yerel 192.168.4.1 icinde)
  c.print("HTTP/1.1 302 Found\r\nLocation: http://192.168.4.1/\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
}

static void setupPortalService(uint32_t nowMs) {
  bool want = wifiMgrIsSetupApActive();
  if (want && !vgSetupServerRunning) {
    vgSetupServer.begin();
    vgSetupDns.setErrorReplyCode(DNSReplyCode::NoError);
    vgSetupDns.start(SETUP_DNS_PORT, "*", IPAddress(192, 168, 4, 1));
    vgSetupServerRunning = true;
    Serial.println("[setup-portal] http://192.168.4.1 + captive DNS (port 53) baslatildi");
  } else if (!want && vgSetupServerRunning) {
    vgSetupDns.stop();
    vgSetupServer.end();
    vgSetupServerRunning = false;
    Serial.println("[setup-portal] + captive DNS kapatildi");
  }
  if (!vgSetupServerRunning) return;
  vgSetupDns.processNextRequest();
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  WiFiClient sc = vgSetupServer.accept();
#else
  WiFiClient sc = vgSetupServer.available();
#endif
  if (sc) {
    vgHandleSetupClient(sc, nowMs);
    sc.stop();
  }
}
