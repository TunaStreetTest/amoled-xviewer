// X viewer -- an ESP-Brookesia phone app.
//
// Brookesia owns the shell: home grid, status bar, recents, and the
// swipe-up-from-bottom home gesture. This app must never consume that
// vertical gesture -- post navigation is horizontal for exactly that reason.
#pragma once

#include <vector>

#include "esp_brookesia.hpp"
#include "x_viewer_client.hpp"

namespace x_viewer {

class XViewerApp : public esp_brookesia::systems::phone::App {
public:
    XViewerApp();
    ~XViewerApp() override = default;

    bool run() override;      // app opened from the launcher
    bool back() override;     // system back
    bool close() override;    // app closed / evicted

private:
    void build_ui();          // card skeleton, built once
    void show(int index);     // bind posts_[index] into the card
    void step(int delta);     // horizontal swipe -> previous / next
    void toggle_like();       // optimistic flip, reverts if the backend says no

    std::vector<Post> posts_;
    int index_ = 0;
    bool busy_ = false;       // one in-flight action at a time

    lv_obj_t *card_    = nullptr;
    lv_obj_t *author_  = nullptr;
    lv_obj_t *when_    = nullptr;
    lv_obj_t *media_   = nullptr;
    lv_obj_t *text_    = nullptr;
    lv_obj_t *heart_   = nullptr;
    lv_obj_t *likes_   = nullptr;
    lv_obj_t *dots_    = nullptr;
};

}  // namespace x_viewer
