// Backend client for the X viewer app.
//
// The device speaks only to the backend leg -- never to api.x.com. Contract:
//   GET  /xviewer/feed           -> {posts:[{id,text,ts,author,metrics,img,liked}]}
//   GET  /xviewer/img/<id>.jpg   -> 368x220 baseline JPEG
//   POST /xviewer/action         -> {id, liked}
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace x_viewer {

struct Post {
    std::string id;
    std::string text;
    std::string author;
    std::string ts;
    std::string img;        // path on the backend, empty when the post has no media
    uint32_t likes   = 0;
    uint32_t reposts = 0;
    bool liked       = false;
};

// Fetches the feed. Returns false and leaves `out` untouched on any failure --
// a network error is a UI state (stale badge), never a crash.
bool fetch_feed(std::vector<Post> &out);

// Downloads pre-scaled media into a caller-owned PSRAM buffer.
// The backend has already sized it to the card slot; nothing is resized here.
bool fetch_image(const std::string &path, uint8_t **buf, size_t *len);

// like == false performs an unlike. `now_liked` receives the backend's
// authoritative state so the optimistic UI can reconcile or revert.
bool post_action(const std::string &id, bool like, bool &now_liked);

}  // namespace x_viewer
