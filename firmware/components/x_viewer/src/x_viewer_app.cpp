#include "x_viewer_app.hpp"

#include "esp_heap_caps.h"
#include "esp_log.h"

namespace x_viewer {
namespace {

constexpr const char *TAG = "x_viewer";

// Panel is 368x448 (CO5300). The card image slot is what the backend
// pre-scales to; nothing here resizes anything.
constexpr int PANEL_W = 368;
constexpr int CARD_W  = 340;
constexpr int CARD_H  = 203;

// Horizontal travel that counts as a page turn.
constexpr int SWIPE_MIN = 40;

}  // namespace

XViewerApp::XViewerApp()
    : esp_brookesia::systems::phone::App(
          {.name = "X viewer", .launcher_icon = {.image = &img_app_x_viewer}},
          {.enable_default_screen = true})
{
}

bool XViewerApp::run()
{
    build_ui();
    if (fetch_feed(posts_) && !posts_.empty()) {
        index_ = 0;
        show(index_);
    } else {
        lv_label_set_text(text_, "feed unavailable");
    }
    return true;
}

bool XViewerApp::back()
{
    // Nothing stacked inside the app -- hand straight back to Brookesia.
    return notifyCoreClosed();
}

bool XViewerApp::close()
{
    posts_.clear();
    return true;
}

void XViewerApp::build_ui()
{
    lv_obj_t *scr = lv_scr_act();
    lv_obj_set_style_bg_color(scr, lv_color_black(), 0);   // true black: AMOLED pixels off

    card_ = lv_obj_create(scr);
    lv_obj_set_size(card_, PANEL_W, LV_PCT(100));
    lv_obj_set_style_bg_color(card_, lv_color_black(), 0);
    lv_obj_set_style_border_width(card_, 0, 0);
    lv_obj_set_style_pad_all(card_, 14, 0);
    lv_obj_set_flex_flow(card_, LV_FLEX_FLOW_COLUMN);

    author_ = lv_label_create(card_);
    when_   = lv_label_create(card_);

    media_ = lv_img_create(card_);
    lv_obj_set_size(media_, CARD_W, CARD_H);

    text_ = lv_label_create(card_);
    lv_label_set_long_mode(text_, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(text_, CARD_W);

    heart_ = lv_btn_create(card_);
    likes_ = lv_label_create(heart_);
    dots_  = lv_label_create(card_);

    lv_obj_add_event_cb(heart_, [](lv_event_t *e) {
        static_cast<XViewerApp *>(lv_event_get_user_data(e))->toggle_like();
    }, LV_EVENT_CLICKED, this);

    // Horizontal only. Vertical gestures belong to the Brookesia shell --
    // swipe-up-from-bottom is the system home gesture and is never consumed here.
    lv_obj_add_event_cb(card_, [](lv_event_t *e) {
        auto *self = static_cast<XViewerApp *>(lv_event_get_user_data(e));
        const lv_dir_t d = lv_indev_get_gesture_dir(lv_indev_get_act());
        if (d == LV_DIR_LEFT)       self->step(+1);
        else if (d == LV_DIR_RIGHT) self->step(-1);
    }, LV_EVENT_GESTURE, this);
}

void XViewerApp::show(int index)
{
    if (posts_.empty()) return;
    index_ = (index + (int)posts_.size()) % (int)posts_.size();
    const Post &p = posts_[index_];

    lv_label_set_text(author_, p.author.c_str());
    lv_label_set_text(text_, p.text.c_str());
    lv_label_set_text_fmt(likes_, "%lu", (unsigned long)p.likes);
    lv_label_set_text_fmt(dots_, "%d/%d", index_ + 1, (int)posts_.size());
    lv_obj_set_style_text_color(heart_,
        p.liked ? lv_color_hex(0xF91880) : lv_color_hex(0x71767B), 0);

    if (p.img.empty()) {
        lv_obj_add_flag(media_, LV_OBJ_FLAG_HIDDEN);
        return;
    }

    uint8_t *buf = nullptr;
    size_t len = 0;
    if (fetch_image(p.img, &buf, &len)) {
        // Pre-scaled 368x220 baseline JPEG -- decoded by the S3's ROM tjpgd.
        static lv_img_dsc_t dsc;
        dsc.data      = buf;
        dsc.data_size = len;
        lv_img_set_src(media_, &dsc);
        lv_obj_clear_flag(media_, LV_OBJ_FLAG_HIDDEN);
    } else {
        lv_obj_add_flag(media_, LV_OBJ_FLAG_HIDDEN);
    }
}

void XViewerApp::step(int delta)
{
    if (posts_.empty()) return;
    show(index_ + delta);
}

void XViewerApp::toggle_like()
{
    if (posts_.empty() || busy_) return;
    busy_ = true;

    Post &p = posts_[index_];
    const bool was = p.liked;

    // Optimistic: flip now, reconcile when the backend answers.
    p.liked = !was;
    p.likes += was ? -1 : 1;
    show(index_);

    bool now_liked = !was;
    if (!post_action(p.id, !was, now_liked)) {
        p.liked = was;                      // revert
        p.likes += was ? 1 : -1;
        ESP_LOGW(TAG, "like failed -- reverted");
    } else {
        p.liked = now_liked;
    }
    show(index_);
    busy_ = false;
}

}  // namespace x_viewer

ESP_UTILS_REGISTER_PLUGIN_WITH_CONSTRUCTOR(
    esp_brookesia::systems::base::App, x_viewer::XViewerApp, "X viewer")
