---
name: android-phone
description: Use an Android phone or emulator from this tower over adb - see what phones exist, take one (lease), install and launch the app, take screenshots, read the screen layout, tap, type, swipe, read logs, and give the phone back. Use whenever a task needs the mobile app on Android: testing a flow, checking a fix on a device, reproducing a bug, taking screenshots for a PR, or when someone says "phone", "emulator", "device" or "adb".
---

# Android phone (adb) in the tower

Phones are adb addresses described in `~/.config/phones/*.conf`: cloud emulators, an emulator on someone's Mac, a
real device. **One driver at a time**: you must lease a phone before using it, and you must give it back.
Each online phone also has its own 📱 tab in the tower's browser page, where people watch (and can tap along).

If `phone` is not found: run `~/.claude/skills/android-phone/bin/phone setup` once (puts `phone` and the `adb`
wrapper in `~/.local/bin`). A new phone is one file: see `phone.conf.example` next to this skill. adb has no real
authentication, so a phone must only ever be reachable on a private network (Tailscale, a VPC, a tunnel).

## Take a phone, give it back
```bash
phone list                 # name, online/offline, who has it
phone use <name>           # lease it for this terminal (starts it first if it has an UP hook, waits for boot)
phone status               # which phone you hold, model, Android version
phone release              # ALWAYS when done, also when you fail or stop early
```
- If `phone use` says it is **in use by someone else, do not use `--force`**: tell the user who holds it and ask.
- A phone with `OWNER=` is someone's personal device: only use it if that person asked you to.
- After `phone use`, plain `adb` talks to your phone (no `-s` needed). `adb devices` shows only what that server sees.
- Never run `adb kill-server`, `start-server`, `connect` or `disconnect` yourself (the wrapper blocks them on shared
  adb servers); `phone use` handles connecting.
- Don't start or stop machines (`phone up/down`) unless the user asked: they cost money and others may use them.

## Look at the screen
```bash
adb exec-out screencap -p > /tmp/screen.png      # then read the PNG to see it
adb shell uiautomator dump /sdcard/ui.xml >/dev/null && adb exec-out cat /sdcard/ui.xml > /tmp/ui.xml
```
`ui.xml` has every element's `text`, `content-desc`, `resource-id` and `bounds="[x1,y1][x2,y2]"`: tap the centre of
the bounds. Prefer finding elements in the XML over guessing coordinates from a screenshot. Take a fresh screenshot
after every action that changes the screen, and wait ~1 s for animations.

## Act
```bash
adb shell input tap X Y
adb shell input text 'hello%sworld'              # %s = space; no quotes/emoji (type them via the app's own keyboard)
adb shell input keyevent KEYCODE_BACK            # also KEYCODE_HOME, KEYCODE_ENTER, KEYCODE_DEL
adb shell input swipe X1 Y1 X2 Y2 300            # scroll: swipe up from lower to upper y
adb shell am start -a android.intent.action.VIEW -d 'https://...'   # open a link / deep link
```

## App
```bash
adb shell pm list packages -3                    # installed apps
adb install -r app.apk
adb shell monkey -p <package> -c android.intent.category.LAUNCHER 1 # launch
adb shell am force-stop <package>; adb shell pm clear <package>      # stop; wipe its data (asks the user first: logs out)
```

## Logs
```bash
adb logcat -c                                     # clear, then reproduce
adb logcat -d -v time | grep -i -E '<package>|ReactNativeJS|AndroidRuntime' | tail -100
```

## Report
Say which phone you used, what you did, what you saw (attach the screenshots that prove it), and that you released it.
