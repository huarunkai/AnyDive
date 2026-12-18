# AnyDive Phone for Android

[中文指南](PHONE.md) · [AndroidWorld](README.md)

Use an Android 13+ test phone on the same trusted LAN as your Mac. The phone shares its screen and performs gestures. The Mac runs the controller and Apple Vision text recognition. It sends screenshots, instructions and optional microphone audio to OpenAI. Model usage may incur charges. Keep private information off screen.

**Start in read-only mode.** Once you enable device control, the agent can act across apps. Fast mode uses the latest screenshot for ordinary navigation and may miss a target while the screen changes. Explicit requests to send messages or monitor and reply can send without further confirmation and overwrite existing drafts. Use a test account. Stopping a task cannot undo actions already taken.

## Build and run

From the repository root on macOS, use Python 3.11+, Swift from Xcode Command Line Tools and OpenSSL with support for `req -addext`. For the APK, set `JAVA_HOME` to JDK 17 and `ANDROID_HOME` to an Android SDK with platform 35 and Build Tools 35.0.0.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r mobile_anydive/requirements.txt
make phone-apk
```

Install `mobile_anydive/android_native/.build/AnyDive-Phone.apk` on the test phone. The build uses a local test signing key and verifies the APK. The package is `app.anydive.phone`. Use `make apk` for the separate AndroidWorld client.

Set `OPENAI_API_KEY` on the Mac or point `ANYDIVE_KEY_FILE` to a private key file outside the repository. Select models your account can access. The first ID in each of `ANYDIVE_VISION_MODELS`, `ANYDIVE_REALTIME_MODELS` and `ANYDIVE_TRANSCRIPTION_MODELS` is used. See [defaults](models.py). Text tasks only need a vision model supporting streaming Responses.

Replace the example IPv4 address with your Mac’s LAN address. This command builds the local Vision helper and starts the service.

```sh
make phone ARGS="--host 192.168.1.20 --port 8877"
```

1. Open the private file whose path appears in the terminal. Transfer the complete line securely to your own phone and paste it into the pairing field. It contains an access token and certificate fingerprint. Never share it or paste an API key into the app. Restarting the service invalidates the previous pairing.
2. Enter a read-only request such as “Describe this screen.” Tap **开始共享屏幕** to start sharing and allow notifications and screen capture. Voice and the floating input bar are optional. The UI and model summaries are primarily in Chinese.
3. To control the device, stop sharing, enable **AnyDive 手机操作** in Accessibility settings and turn on **允许自动操作手机**. Try “Go home.” Fast mode is the only control mode. Gestures and text editing use Android accessibility and the active input connection. The app does not request the accessibility node tree.
4. Continuous sessions keep sharing after a task finishes. Stop sharing from the notification or **停止共享和收音** in the app. Stop the Mac service with Ctrl+C. Only one client can connect at a time.

The server logs diagnostic events by default. Leave `ANYDIVE_TEXT_LOG` and `ANYDIVE_FRAME_DIR` unset to avoid saving request contents and images. Never expose the port to the public internet. Run `make test-mobile` for offline tests, including local loopback connections.
