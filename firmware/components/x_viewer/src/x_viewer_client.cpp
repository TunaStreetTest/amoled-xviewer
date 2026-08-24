#include "x_viewer_client.hpp"

#include <cstdlib>
#include <cstring>

#include "cJSON.h"
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "esp_log.h"

namespace x_viewer {
namespace {

constexpr const char *TAG  = "x_viewer_client";
constexpr const char *BASE = CONFIG_X_VIEWER_BACKEND_URL;
// The feed is device-sized on purpose; this ceiling is a guard, not a target.
constexpr size_t MAX_BODY = 32 * 1024;

// Collects a response body into a heap buffer. Returns nullptr on failure;
// the caller always frees.
char *http_get(const std::string &url, size_t *out_len)
{
    esp_http_client_config_t cfg = {};
    cfg.url             = url.c_str();
    cfg.timeout_ms      = 8000;
    cfg.buffer_size     = 2048;
    esp_http_client_handle_t c = esp_http_client_init(&cfg);
    if (!c) return nullptr;

    char *body = nullptr;
    if (esp_http_client_open(c, 0) != ESP_OK) goto done;
    {
        const int len = esp_http_client_fetch_headers(c);
        const int status = esp_http_client_get_status_code(c);
        if (status != 200) {
            ESP_LOGW(TAG, "GET %s -> HTTP %d", url.c_str(), status);
            goto done;
        }
        // Chunked responses report -1; cap either way.
        const size_t cap = (len > 0 && (size_t)len < MAX_BODY) ? (size_t)len : MAX_BODY;
        body = (char *)heap_caps_malloc(cap + 1, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (!body) goto done;

        size_t got = 0;
        while (got < cap) {
            const int n = esp_http_client_read(c, body + got, cap - got);
            if (n <= 0) break;
            got += (size_t)n;
        }
        body[got] = '\0';
        if (out_len) *out_len = got;
    }
done:
    esp_http_client_close(c);
    esp_http_client_cleanup(c);
    return body;
}

uint32_t jnum(cJSON *o, const char *k)
{
    cJSON *v = cJSON_GetObjectItem(o, k);
    return cJSON_IsNumber(v) ? (uint32_t)v->valuedouble : 0;
}

std::string jstr(cJSON *o, const char *k)
{
    cJSON *v = cJSON_GetObjectItem(o, k);
    return (cJSON_IsString(v) && v->valuestring) ? std::string(v->valuestring) : std::string();
}

}  // namespace

bool fetch_feed(std::vector<Post> &out)
{
    char *body = http_get(std::string(BASE) + "/xviewer/feed", nullptr);
    if (!body) return false;

    cJSON *root = cJSON_Parse(body);
    heap_caps_free(body);
    if (!root) return false;

    cJSON *arr = cJSON_GetObjectItem(root, "posts");
    if (!cJSON_IsArray(arr)) { cJSON_Delete(root); return false; }

    std::vector<Post> parsed;
    cJSON *it = nullptr;
    cJSON_ArrayForEach(it, arr) {
        Post p;
        p.id     = jstr(it, "id");
        p.text   = jstr(it, "text");
        p.author = jstr(it, "author");
        p.ts     = jstr(it, "ts");
        p.img    = jstr(it, "img");
        p.liked  = cJSON_IsTrue(cJSON_GetObjectItem(it, "liked"));
        if (cJSON *m = cJSON_GetObjectItem(it, "metrics")) {
            p.likes   = jnum(m, "likes");
            p.reposts = jnum(m, "reposts");
        }
        if (!p.id.empty()) parsed.push_back(std::move(p));
    }
    cJSON_Delete(root);

    if (parsed.empty()) return false;   // keep whatever we were already showing
    out.swap(parsed);
    return true;
}

bool fetch_image(const std::string &path, uint8_t **buf, size_t *len)
{
    if (path.empty()) return false;
    size_t got = 0;
    char *body = http_get(std::string(BASE) + path, &got);
    if (!body || got == 0) { if (body) heap_caps_free(body); return false; }
    *buf = reinterpret_cast<uint8_t *>(body);   // caller frees with heap_caps_free
    *len = got;
    return true;
}

bool post_action(const std::string &id, bool like, bool &now_liked)
{
    const std::string url  = std::string(BASE) + "/xviewer/action";
    const std::string body = "{\"id\":\"" + id + "\",\"action\":\"" +
                             (like ? "like" : "unlike") + "\"}";

    esp_http_client_config_t cfg = {};
    cfg.url        = url.c_str();
    cfg.method     = HTTP_METHOD_POST;
    cfg.timeout_ms = 8000;
    esp_http_client_handle_t c = esp_http_client_init(&cfg);
    if (!c) return false;

    esp_http_client_set_header(c, "Content-Type", "application/json");
    esp_http_client_set_post_field(c, body.c_str(), body.size());

    bool ok = false;
    if (esp_http_client_perform(c) == ESP_OK &&
        esp_http_client_get_status_code(c) == 200) {
        // The backend echoes authoritative state; trust it over the optimistic flip.
        now_liked = like;
        ok = true;
    } else {
        ESP_LOGW(TAG, "action %s on %s failed", like ? "like" : "unlike", id.c_str());
    }
    esp_http_client_cleanup(c);
    return ok;
}

}  // namespace x_viewer
