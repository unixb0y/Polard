#include "web.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "detector.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "settings.h"
#include "site_config.h"
#include "status.h"

static const char *TAG = "web";
static char s_auth[160];  // expected "Basic base64(user:pass)", empty = no login

static const char PAGE[] = R"HTML(<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>polard cam</title>
<style>
:root{--bg:#f6f4fb;--card:#fff;--line:#ebe7f3;--ink:#1d1a2e;--dim:#77708f;--faint:#b4aec6;--soft:#faf9fd;--acc:#e2449e;--green:#18a95f;--red:#d93a4c}
*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:auto;padding:16px 14px 32px}
header{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px}
h1{margin:0 auto 0 2px;font-size:22px;font-weight:800;letter-spacing:-.02em}
.pill{display:inline-flex;gap:6px;align-items:center;font-size:12.5px;color:var(--dim);background:#fff;border:1px solid var(--line);padding:4px 10px;border-radius:99px;white-space:nowrap}
.pill i{width:8px;height:8px;border-radius:50%;background:var(--faint)}
.pill.ok i{background:var(--green)}.pill.bad{color:var(--red);border-color:#f3c6cc}.pill.bad i{background:var(--red)}
.pill.cat{color:var(--green);background:#e3f8ec;border-color:#e3f8ec;font-weight:600}.pill.cat i{background:var(--green);animation:p 1.6s infinite}
@keyframes p{from{box-shadow:0 0 0 0 #18a95f77}to{box-shadow:0 0 0 8px #18a95f00}}
.card{background:var(--card);border-radius:20px;box-shadow:0 1px 2px #1d1a2e0d,0 8px 30px -14px #4a2f8a22;padding:16px;margin-bottom:14px}
.k{font-size:11.5px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--dim)}
.hd{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px}
.shot{position:relative;border-radius:14px;overflow:hidden;background:#1d1a2e;aspect-ratio:4/3}
.shot img{display:block;width:100%;height:100%;object-fit:contain}
.shot .cap{position:absolute;left:8px;bottom:8px;font-size:12px;font-weight:600;color:#fff;background:#1d1a2e99;padding:2px 9px;border-radius:99px}
.legend{display:flex;gap:12px;flex-wrap:wrap;font-size:12px;color:var(--dim);margin-top:8px}
.legend b{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:4px;vertical-align:-1px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(112px,1fr));gap:8px}
.tile{border-radius:14px;padding:9px 11px;background:var(--soft);box-shadow:inset 0 0 0 1px var(--line)}
.tile small{display:block;font-size:11.5px;font-weight:600;color:var(--dim)}.tile b{font-size:16px;font-variant-numeric:tabular-nums}
.foot{font-size:12px;color:var(--faint);margin-top:10px}
.grp{margin-top:14px}.grp:first-of-type{margin-top:4px}
.grp>.k{margin-bottom:4px;display:block}
.f{display:flex;align-items:center;gap:12px;padding:8px 0;border-bottom:1px solid var(--line)}.grp .f:last-child{border:0}
.f span{flex:1;font-size:14px}.f span small{display:block;color:var(--dim);font-size:12px}
input[type=number],select{width:110px;background:var(--soft);color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:7px 9px;font:inherit;font-size:15px}
.sw{position:relative;width:38px;height:22px;flex:none}.sw input{position:absolute;inset:0;opacity:0;margin:0;width:100%;height:100%;cursor:pointer}
.sw i{position:absolute;inset:0;border-radius:99px;background:#d9d3ea;transition:.15s}.sw i::after{content:"";position:absolute;left:3px;top:3px;width:16px;height:16px;border-radius:50%;background:#fff;transition:.15s}
.sw input:checked+i{background:var(--acc)}.sw input:checked+i::after{left:19px}
.btn{border:1px solid var(--line);background:#fff;color:var(--ink);border-radius:12px;min-height:40px;padding:7px 14px;font:inherit;font-weight:600;cursor:pointer}
.btn.pri{background:var(--ink);color:#fff;border-color:var(--ink)}.btn.on{border-color:var(--acc);color:var(--acc);box-shadow:inset 0 0 0 1px var(--acc)}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px}
.msg{font-size:13px;color:var(--dim)}.msg.err{color:var(--red)}
input[type=file]{font:inherit;font-size:13px;flex:1;min-width:0}
</style></head><body><main>
<header><h1>polard cam</h1><span class="pill" id="p-cat"><i></i>…</span><span class="pill" id="p-mqtt"><i></i>MQTT</span><span class="pill" id="p-ir"><i></i>IR</span></header>

<section class="card"><div class="hd"><span class="k">Snapshot</span>
 <div style="display:flex;gap:6px"><button class="btn" onclick="snap()">Refresh</button><button class="btn" id="auto" onclick="auto(!autoOn)">Auto</button></div></div>
 <div class="shot"><img id="snap" alt="snapshot"><span class="cap" id="snap-t"></span></div>
 <div class="legend"><span><b style="background:#0000ff"></b>region of interest</span><span><b style="background:#ff0000"></b>counts as cat</span><span><b style="background:#ffff00"></b>below threshold</span></div>
</section>

<section class="card"><div class="hd"><span class="k">Status</span></div>
 <div class="tiles" id="tiles"></div><div class="foot" id="foot"></div>
</section>

<section class="card"><div class="hd"><span class="k">Settings</span><span class="msg">saved on the camera, active right away</span></div>
 <div id="cfg"></div>
 <div class="row"><button class="btn pri" onclick="save()">Save</button><button class="btn" onclick="load()">Undo changes</button><span class="msg" id="msg"></span></div>
</section>

<section class="card"><div class="hd"><span class="k">Firmware update</span></div>
 <div class="row" style="margin-top:0"><input type="file" id="fw" accept=".bin"><button class="btn" onclick="upd()">Upload</button></div>
 <div class="msg" id="upmsg" style="margin-top:8px"></div>
</section>
</main><script>
const $=id=>document.getElementById(id);
const GROUPS=[
 ['Detection',{score:['Cat threshold','0.3–0.99; higher = fewer false alarms'],near_frames:['Frames before "cat"','cat frames in a row'],leave_s:['Seconds before "gone"','without a cat frame']}],
 ['Region of interest',{roi_x:['Left','frame pixels (640×480)'],roi_y:['Top',''],roi_w:['Width','0 = whole frame'],roi_h:['Height','']}],
 ['Night',{ir_mode:['IR light',''],ir_on_lux:['IR on below','lux'],ir_off_lux:['IR off above','lux'],ir_duty:['IR brightness','percent'],night_boost:['Night brightness','0 off, 1–3 brighter but grainier'],ir_gray:['Grayscale under IR','model, photos and snapshot']}],
 ['Photos to polard',{photo_every_s:['Photo every','seconds while the cat stays; 0 = on arrival only'],photo_max:['Photos per visit','0 = none']}],
 ['Image',{vflip:['Flip vertically',''],hmirror:['Mirror','']}]];
let cfg={},autoOn=false,autoT=null;
function snap(){const t=new Date();$('snap').src='/snapshot.jpg?'+t.getTime();$('snap').onload=()=>{$('snap-t').textContent=t.toLocaleTimeString()}}
function auto(on){autoOn=on;$('auto').classList.toggle('on',on);clearInterval(autoT);if(on){snap();autoT=setInterval(snap,2000)}}
function pill(id,cls,txt){$(id).className='pill '+cls;$(id).innerHTML='<i></i>'+txt}
function up(s){const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h>23?Math.floor(h/24)+' d '+h%24+' h':h?h+' h '+m+' min':m+' min'}
async function status(){try{const s=await (await fetch('/status')).json();
 pill('p-cat',s.cat?'cat':'',s.cat?'cat at the feeder':'no cat');pill('p-mqtt',!s.mqtt?'bad':s.tls?'ok':'',!s.mqtt?'MQTT down':s.tls?'MQTT · encrypted':'MQTT unencrypted · no photos');
 pill('p-ir',s.ir?'ok':'',s.ir?'IR on':'IR off');
 const t=[['Score',s.score],['Last cat',s.last_cat_s<0?'never':s.last_cat_s<90?s.last_cat_s+' s ago':up(s.last_cat_s)+' ago'],['Speed',s.fps+' fps'],['Model',s.infer_ms+' ms'],
  ['Light',s.lux<0?'–':s.lux+' lux'],['Exposure',s.night?'night '+s.night:'day'],['Wi-Fi',s.rssi!=null?s.rssi+' dBm':'–']];
 $('tiles').innerHTML=t.map(([k,v])=>`<div class="tile"><small>${k}</small><b>${v}</b></div>`).join('');
 $('foot').textContent=`firmware ${s.fw} · up ${up(s.up_s)}`+(s.ip?' · '+s.ip:'')}
 catch(e){pill('p-mqtt','bad','camera unreachable')}}
function field(k,label,help){const v=cfg[k];let inp;
 if(typeof v=='boolean')inp=`<label class="sw"><input type="checkbox" id="c_${k}" ${v?'checked':''}><i></i></label>`;
 else if(k=='ir_mode')inp=`<select id="c_${k}">${['auto (light sensor)','always on','always off'].map((n,i)=>`<option value="${i}"${v==i?' selected':''}>${n}</option>`).join('')}</select>`;
 else inp=`<input type="number" step="any" id="c_${k}" value="${v}">`;
 return `<div class="f"><span>${label}${help?`<small>${help}</small>`:''}</span>${inp}</div>`}
async function load(){cfg=await (await fetch('/config')).json();const seen=new Set();
 let h=GROUPS.map(([g,fs])=>{const ks=Object.keys(fs).filter(k=>k in cfg);ks.forEach(k=>seen.add(k));
  return ks.length?`<div class="grp"><span class="k">${g}</span>${ks.map(k=>field(k,...fs[k])).join('')}</div>`:''}).join('');
 const rest=Object.keys(cfg).filter(k=>!seen.has(k));
 if(rest.length)h+=`<div class="grp"><span class="k">Other</span>${rest.map(k=>field(k,k,'')).join('')}</div>`;
 $('cfg').innerHTML=h;$('msg').textContent='';$('msg').className='msg'}
async function save(){const o={};for(const k in cfg){const e=$('c_'+k);o[k]=e.type=='checkbox'?e.checked:Number(e.value)}
 const r=await fetch('/config',{method:'POST',body:JSON.stringify(o)});
 if(r.ok){await load();$('msg').textContent='Saved';snap()}else{$('msg').textContent=await r.text();$('msg').className='msg err'}}
async function upd(){const f=$('fw').files[0];if(!f){$('upmsg').textContent='Choose a .bin file first.';return}
 $('upmsg').textContent='Uploading… (the camera restarts afterwards)';
 try{const r=await fetch('/update',{method:'POST',body:f});$('upmsg').textContent=await r.text()}catch(e){$('upmsg').textContent='Upload failed: '+e.message}}
snap();status();load();setInterval(status,2000);
</script></body></html>)HTML";

// Standard base64 with padding. Returns the output length (out must hold 4 * ceil(n / 3) + 1).
static size_t b64(const uint8_t *in, size_t n, char *out)
{
    static const char T[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    size_t o = 0;
    for (size_t i = 0; i < n; i += 3) {
        uint32_t v = (uint32_t)in[i] << 16 | (i + 1 < n ? in[i + 1] << 8 : 0) | (i + 2 < n ? in[i + 2] : 0);
        out[o++] = T[v >> 18 & 63];
        out[o++] = T[v >> 12 & 63];
        out[o++] = i + 1 < n ? T[v >> 6 & 63] : '=';
        out[o++] = i + 2 < n ? T[v & 63] : '=';
    }
    out[o] = 0;
    return o;
}

static bool authed(httpd_req_t *r)
{
    if (!s_auth[0]) return true;
    char got[sizeof(s_auth)];
    if (httpd_req_get_hdr_value_str(r, "Authorization", got, sizeof(got)) == ESP_OK && strcmp(got, s_auth) == 0) {
        return true;
    }
    httpd_resp_set_status(r, "401 Unauthorized");
    httpd_resp_set_hdr(r, "WWW-Authenticate", "Basic realm=\"polard-cam\"");
    httpd_resp_send(r, nullptr, 0);
    return false;
}

static esp_err_t page(httpd_req_t *r)
{
    if (!authed(r)) return ESP_OK;
    httpd_resp_set_type(r, "text/html");
    return httpd_resp_send(r, PAGE, sizeof(PAGE) - 1);
}

static esp_err_t snapshot(httpd_req_t *r)
{
    if (!authed(r)) return ESP_OK;
    uint8_t *jpg;
    size_t len;
    if (!detector_snapshot(&jpg, &len, 3000)) {
        httpd_resp_send_err(r, HTTPD_500_INTERNAL_SERVER_ERROR, "no frame (camera not running?)");
        return ESP_OK;
    }
    httpd_resp_set_type(r, "image/jpeg");
    httpd_resp_set_hdr(r, "Cache-Control", "no-store");
    esp_err_t e = httpd_resp_send(r, (const char *)jpg, len);
    free(jpg);
    return e;
}

static esp_err_t send_json(httpd_req_t *r, char *j)
{
    httpd_resp_set_type(r, "application/json");
    esp_err_t e = httpd_resp_sendstr(r, j ? j : "{}");
    free(j);
    return e;
}

static esp_err_t status_get(httpd_req_t *r)
{
    if (!authed(r)) return ESP_OK;
    return send_json(r, status_json());
}

static esp_err_t config_get(httpd_req_t *r)
{
    if (!authed(r)) return ESP_OK;
    return send_json(r, settings_to_json());
}

static esp_err_t config_post(httpd_req_t *r)
{
    if (!authed(r)) return ESP_OK;
    if (r->content_len == 0 || r->content_len > 2048) {
        httpd_resp_send_err(r, HTTPD_400_BAD_REQUEST, "body must be a JSON object up to 2 KB");
        return ESP_OK;
    }
    char *body = (char *)calloc(1, r->content_len + 1);
    size_t got = 0;
    while (body && got < r->content_len) {
        int n = httpd_req_recv(r, body + got, r->content_len - got);
        if (n <= 0) break;
        got += n;
    }
    char err[120] = "incomplete body";
    bool ok = body && got == r->content_len && settings_update_json(body, err, sizeof(err));
    free(body);
    if (!ok) {
        httpd_resp_send_err(r, HTTPD_400_BAD_REQUEST, err);
        return ESP_OK;
    }
    return send_json(r, settings_to_json());
}

static void restart_task(void *)
{
    vTaskDelay(pdMS_TO_TICKS(1000));
    esp_restart();
}

static esp_err_t update_post(httpd_req_t *r)
{
    if (!authed(r)) return ESP_OK;
    const esp_partition_t *part = esp_ota_get_next_update_partition(nullptr);
    if (!part || r->content_len == 0 || r->content_len > part->size) {
        httpd_resp_send_err(r, HTTPD_400_BAD_REQUEST, "send the firmware .bin as the request body");
        return ESP_OK;
    }
    esp_ota_handle_t h;
    if (esp_ota_begin(part, OTA_WITH_SEQUENTIAL_WRITES, &h) != ESP_OK) {
        httpd_resp_send_err(r, HTTPD_500_INTERNAL_SERVER_ERROR, "OTA begin failed");
        return ESP_OK;
    }
    ESP_LOGI(TAG, "firmware update: %u bytes to %s", (unsigned)r->content_len, part->label);
    char *buf = (char *)malloc(4096);
    size_t left = r->content_len;
    bool ok = buf != nullptr;
    while (ok && left > 0) {
        int n = httpd_req_recv(r, buf, left < 4096 ? left : 4096);
        if (n == HTTPD_SOCK_ERR_TIMEOUT) continue;
        if (n <= 0 || esp_ota_write(h, buf, n) != ESP_OK) ok = false;
        else left -= n;
    }
    free(buf);
    if (!ok) {
        esp_ota_abort(h);
        httpd_resp_send_err(r, HTTPD_500_INTERNAL_SERVER_ERROR, "upload or flash write failed");
        return ESP_OK;
    }
    if (esp_ota_end(h) != ESP_OK || esp_ota_set_boot_partition(part) != ESP_OK) {
        httpd_resp_send_err(r, HTTPD_400_BAD_REQUEST, "image rejected (not a valid firmware for this board?)");
        return ESP_OK;
    }
    httpd_resp_sendstr(r, "OK, restarting. If the new firmware fails to come up, the camera rolls back.");
    xTaskCreate(restart_task, "restart", 2048, nullptr, 5, nullptr);
    return ESP_OK;
}

void web_start()
{
    if (SITE_WEB_PASS[0]) {
        char plain[96];  // base64 of up to 95 bytes = 128 chars, fits s_auth after "Basic "
        snprintf(plain, sizeof(plain), "%s:%s", SITE_WEB_USER, SITE_WEB_PASS);
        strcpy(s_auth, "Basic ");
        b64((const uint8_t *)plain, strlen(plain), s_auth + 6);
    } else {
        ESP_LOGW(TAG, "SITE_WEB_PASS is empty: the web page has no login");
    }

    httpd_config_t c = HTTPD_DEFAULT_CONFIG();
    c.stack_size = 8192;
    c.recv_wait_timeout = 10;
    httpd_handle_t srv;
    if (httpd_start(&srv, &c) != ESP_OK) {
        ESP_LOGE(TAG, "web server failed to start");
        return;
    }
    const httpd_uri_t uris[] = {
        {"/", HTTP_GET, page, nullptr},
        {"/snapshot.jpg", HTTP_GET, snapshot, nullptr},
        {"/status", HTTP_GET, status_get, nullptr},
        {"/config", HTTP_GET, config_get, nullptr},
        {"/config", HTTP_POST, config_post, nullptr},
        {"/update", HTTP_POST, update_post, nullptr},
    };
    for (const auto &u : uris) httpd_register_uri_handler(srv, &u);
}
