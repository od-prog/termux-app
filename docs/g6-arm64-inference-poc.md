# G6.1 — ARM64 llama.cpp JNI inference proof of concept

**Status:** Implementation spike; acceptance pending execution evidence  
**Branch:** `milestone/g6-arm64-inference-poc`  
**Scope:** Native inference only. No chat UI, model manager, OpenCode integration, autonomous agent, or background service.

## Pinned inputs

| Component | Pin |
|---|---|
| llama.cpp | Release `v1.3.0`, commit `f1abd29bce8675f9c57a8d970e8a520b37f87b2a` |
| Android NDK | `29.0.14206865` |
| ABI | `arm64-v8a` |
| Android native API floor | API 21 |
| Model | SmolLM2-135M-Instruct Q4_K_M |
| Model repository revision | `8637628433dc3df4a2d363adc89e4c3917f299dc` |
| Model size | 105,454,144 bytes |
| Model SHA-256 | `ed5fa30c487b282ec156c29062f1222e5c20875a944ac98289dbd242e947f747` |
| Model licence | Apache-2.0 |

The model is downloaded only by the instrumentation test into the app cache. It is not bundled in the repository or APK. The test checks exact byte length and SHA-256 before loading.

## Build isolation

- `ai-native/CMakeLists.txt` builds a separate `czai-poc` JNI library and statically links llama.cpp.
- Gradle integration is opt-in: `-PczAiPoc=true -PczAiLlamaSourceDir=<pinned checkout>`.
- Generated JNI output is staged under `app/build/generated/czAiJniLibs/arm64-v8a`.
- Existing `app/src/main/cpp/Android.mk` remains the bootstrap-only build and is not changed.
- Normal app builds do not clone, build, or package llama.cpp.

The native build starts with a portable CPU baseline: `GGML_NATIVE=OFF`, `GGML_OPENMP=OFF`, `GGML_LLAMAFILE=OFF`, KleidiAI and optional GPU backends disabled, and no OpenSSL dependency. Do not add a global `-march` flag.

## JNI proof surface

The wrapper exposes only the minimum test API: create model/context/batch/sampler; generate on a worker thread and deliver token strings through a Java callback; cancel from another thread using an atomic flag; destroy the handle with shared ownership protecting in-flight calls; and report live engine count and process RSS/HWM.

The instrumentation test exercises model loading, streamed tokens, cross-thread cancellation, unload, reload, and zero remaining native engine owners. It records PSS, native heap, `/proc/self/status`, Android thermal status/headroom, model/runtime pins, device, and ABI.

RSS/PSS may not return immediately to the pre-load value because native allocators and the OS can retain freed pages. The deterministic release assertion is the native owner count returning to zero, alongside repeated load/generate/unload and recorded memory snapshots.

## Run locally

1. Install Android SDK/NDK `29.0.14206865`, CMake 3.31.6, and an ARM64 Android 35 emulator.
2. Check out llama.cpp at the exact commit above into `llama.cpp/`.
3. Run:

```sh
./gradlew --no-daemon \
  -PczAiPoc=true \
  -PczAiLlamaSourceDir="$PWD/llama.cpp" \
  assembleDebug assembleDebugAndroidTest

./gradlew --no-daemon \
  -PczAiPoc=true \
  -PczAiLlamaSourceDir="$PWD/llama.cpp" \
  connectedDebugAndroidTest
```

The dedicated workflow is `.github/workflows/g6-arm64-inference-poc.yml`. It builds and runs the instrumentation test on an ARM64 Android 35 emulator and uploads the report plus thermal/memory diagnostics.

**Installation safety:** this proof workflow uses the repository's default `com.termux` application identity on a disposable emulator. Do not install its debug APK on a personal device that has the official Termux app. A physical CZ device test must first use the existing custom-prefix preparation/build path and verify `com.termux.dev` plus `/data/data/com.termux.dev/files/usr`; that is not claimed by this G6.1 emulator proof.

## Acceptance status

This implementation is not considered proven until the dedicated workflow has a successful ARM64 emulator run and the uploaded report confirms:

- ARM64 ABI and Android API are correct.
- Pinned GGUF download passes size and SHA-256 verification.
- Native model/context load succeeds.
- At least one generated token reaches the Java callback.
- Cross-thread cancellation returns `RESULT_CANCELLED`.
- Closing the engine returns live native engine count to zero.
- A subsequent load/generation/unload cycle succeeds.
- Memory and thermal measurements are present.

A successful cross-compile alone does not satisfy these criteria. TECNO KM5 physical-device measurements remain a later G6.6 compatibility check.