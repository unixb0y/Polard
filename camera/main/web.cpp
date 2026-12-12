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
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>polard cam</title>
<style>
body{font:15px system-ui,sans-serif;margin:0;background:#f6f7f9;color:#222}
main{max-width:720px;margin:auto;padding:16px}
h1{font-size:20px;margin:0 0 12px}
.card{background:#fff;border-radius:10px;padding:12px 14px;margin-bottom:12px;box-shadow:0 1px 3px #0001}
img{width:100%;border-radius:6px;background:#ddd;min-height:120px}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.pill{padding:2px 10px;border-radius:99px;background:#eee}
.cat{background:#d9f5dd;color:#11602a}
label{display:flex;justify-content:space-between;gap:8px;padding:3px 0}
input[type=number]{width:90px}
button{padding:6px 14px;border-radius:6px;border:1px solid #bbb;background:#fff;cursor:pointer}
#msg{color:#a33}
small{color:#777}
</style></head><body><main>
<h1>polard cam</h1>
<div class="card"><img id="snap" alt="snapshot">
<div class="row" style="margin-top:8px"><button onclick="snap()">Refresh</button>
<label style="display:inline-flex"><input type="checkbox" id="auto"> auto (2 s)</label>
<small>blue = ROI, red = counts as cat, yellow = below threshold</small></div></div>
<div class="card"><div class="row" id="st"></div></div>
<div class="card"><b>Settings</b> <small>saved on the camera, active right away</small>
<div id="cfg"></div><div class="row"><button onclick="save()">Save</button><span id="msg"></span></div></div>
<div class="card"><b>Firmware update</b><div class="row">
<input type="file" id="fw" accept=".bin"><button onclick="upd()">Upload</button><span id="upmsg"></span></div></div>
</main><script>
const $=id=>document.getElementById(id);
const help={score:'cat threshold (0.3-0.99)',near_frames:'frames before NEAR',leave_s:'seconds before LEAVE',
roi_x:'ROI x',roi_y:'ROI y',roi_w:'ROI width (0 = whole frame)',roi_h:'ROI height',
ir_mode:'IR: 0 auto, 1 on, 2 off',ir_on_lux:'IR on below lux',ir_off_lux:'IR off above lux',ir_duty:'IR brightness %',
ir_gray:'grayscale input while IR is on',vflip:'flip vertically',hmirror:'mirror'};
let cfg={};
function snap(){$('snap').src='/snapshot.jpg?'+Date.now()}
setInterval(()=>{if($('auto').checked)snap()},2000);
async function status(){try{const s=await (await fetch('/status')).json();
$('st').innerHTML=`<span class="pill ${s.cat?'cat':''}">${s.cat?'cat':'no cat'}</span>
<span>score ${s.score}</span><span>last cat ${s.last_cat_s<0?'never':s.last_cat_s+' s ago'}</span>
<span>${s.fps} fps, ${s.infer_ms} ms</span><span>lux ${s.lux}</span><span>IR ${s.ir?'on':'off'}</span>
<span>MQTT ${s.mqtt?'ok':'down'}</span><span>RSSI ${s.rssi}</span><small>fw ${s.fw}, up ${s.up_s} s</small>`}catch(e){}}
setInterval(status,2000);
async function load(){cfg=await (await fetch('/config')).json();
$('cfg').innerHTML=Object.keys(cfg).map(k=>typeof cfg[k]=='boolean'
?`<label>${help[k]||k}<input type="checkbox" id="c_${k}" ${cfg[k]?'checked':''}></label>`
:`<label>${help[k]||k}<input type="number" step="any" id="c_${k}" value="${cfg[k]}"></label>`).join('')}
async function save(){const o={};for(const k in cfg){const e=$('c_'+k);o[k]=e.type=='checkbox'?e.checked:Number(e.value)}
const r=await fetch('/config',{method:'POST',body:JSON.stringify(o)});
$('msg').textContent=r.ok?'saved':await r.text();if(r.ok){load();snap()}}
async function upd(){const f=$('fw').files[0];if(!f)return;$('upmsg').textContent='uploading...';
const r=await fetch('/update',{method:'POST',body:f});$('upmsg').textContent=await r.text()}
snap();status();load();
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
