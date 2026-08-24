# `x_viewer` — ESP-Brookesia app component

Drop-in component for factory ESP-Brookesia on the Waveshare
ESP32-S3-Touch-AMOLED-1.8 V2. Registers an **X viewer** tile (112 × 112) on the
launcher home screen, alongside Ember (issue #184) and the stock apps.

```
your-brookesia-project/
  components/
    ember/        # steven-matison/ember   (#184)
    x_viewer/     # this component         (#183)
```

## Status — honest accounting

| Part | State |
|---|---|
| Backend contract (`/xviewer/feed`, `/xviewer/img`, `/xviewer/action`) | **built and verified** against live X — see the repo README |
| Simulator (pixel-true 368 × 448, same contract) | **built and verified** |
| This component | **skeleton, never compiled** |

The skeleton has not been built, flashed, or run. There is no ESP-IDF on the
authoring host, and the board is unplugged. It follows the Brookesia app pattern
(`systems::phone::App` + `ESP_UTILS_REGISTER_PLUGIN_WITH_CONSTRUCTOR`) as
documented for Ember in `amoled-ember-plan.md`, but it has **not** been checked
against Ember's actual component tree — `steven-matison/ember` is not readable
from this account. Expect the class/registration details to need reconciling
against that repo before the first successful build.

What is *not* guesswork: the panel geometry, the card image slot, the endpoint
shapes, and the JSON — all of those are pinned by the verified backend and the
simulator, so the UI logic here is transcribing a working design rather than
inventing one.

## Gestures

| Input | Does |
|---|---|
| Swipe L / R | previous / next post |
| Tap heart | like / unlike (optimistic, reverts on failure) |
| Tap text | expand / collapse a truncated post |
| Swipe up from bottom | **Brookesia home — system gesture, never consumed here** |

## Config

`idf.py menuconfig` → *X viewer*:

- `CONFIG_X_VIEWER_BACKEND_URL` — e.g. `http://192.168.1.121:8091`
- `CONFIG_X_VIEWER_FEED_COUNT` — posts to hold in RAM (default 10)

Images arrive pre-scaled to 368 × 220 baseline JPEG (~17 KB each), decoded with
the ESP32-S3's ROM tjpgd into PSRAM. The device never resizes anything.
