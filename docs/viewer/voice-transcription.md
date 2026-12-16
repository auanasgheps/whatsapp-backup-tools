[← Back to Main Readme](../../README.md) • [Viewer Guide](index.md) • [Archiver Guide](../archiver/index.md) • [Sweeper Guide](../sweeper/index.md)

# Voice Note Transcription & De-Mumbling

The `Viewer` can transcribe WhatsApp voice notes, highlight words in sync with audio playback, index transcripts for full-text search, and optionally clean up filler words and stutters ("de-mumbling") using a local AI server.

This is an advanced setup that requires understanding of hosting LLM / AI models on your own hardware.

> **100% Local** — `wab-viewer` does not bundle AI models or Python ML frameworks. Instead, it connects to any **OpenAI-compatible** server you host on your own machine or local network (such as **Speaches**, **`whisper.cpp`**, **Ollama**, or **LM Studio**).

---

## Table of Contents

- [How It Works](#how-it-works)
- [What Is Supported](#what-is-supported)
- [Recommendations](#recommendations)
- [Quick Setup Examples](#quick-setup-examples)
  - [Stage 1: Speaches (Recommended — NVIDIA GPU & CPU)](#stage-1-speaches-recommended--nvidia-gpu--cpu)
  - [Stage 1: LocalAI (AMD, Intel Arc & Integrated GPUs)](#stage-1-localai-amd-intel-arc--integrated-gpus)
  - [Stage 1: whisper.cpp (Apple Silicon & Lightweight Native C++ Alternative)](#stage-1-whispercpp-apple-silicon--lightweight-native-c-alternative)
  - [Stage 2: Ollama (Optional De-Mumbling LLM)](#stage-2-ollama-optional-de-mumbling-llm)
- [Configuring wab-viewer](#configuring-wab-viewer)
- [Using Voice Transcription in Chats](#using-voice-transcription-in-chats)
- [Privacy, Storage & Deduplication](#privacy-storage--deduplication)
- [Troubleshooting & Tips](#troubleshooting--tips)

---

## How It Works

Voice transcription uses an optional **two-stage pipeline**:

```mermaid
flowchart LR
    A["Voice Note (.opus / .m4a)"] --> B["Stage 1: STT Server<br/>/v1/audio/transcriptions"]
    B --> C["Raw Transcript<br/>+ Word Timestamps"]
    C --> D{"Stage 2 Cleanup<br/>Enabled?"}
    D -- "No" --> E["Save & Index in<br/>.wa_viewer.db"]
    D -- "Yes" --> F["Stage 2: Cleanup LLM<br/>/v1/chat/completions"]
    F --> G["Cleaned Transcript<br/>+ Aligned Timestamps"]
    G --> E
```

1. **Stage 1 — Speech-to-Text (STT)** *(Required)*:
   - Sends the voice note audio file to your local Whisper or Parakeet server.
   - Requests `verbose_json` with **word-level timestamps** and **Voice Activity Detection** to reduce silence hallucinations.
   - Word timestamps power the interactive "karaoke" highlighting during playback and let you click any word to jump directly to that timestamp.
2. **Stage 2 — Cleanup / De-Mumbling** *(Optional)*:
   - Sends the raw transcript to a local chat-completion LLM at low temperature (`0.1`).
   - Removes filler words (*"um"*, *"uh"*), stutters, and false starts while preserving the original language, tone, names, and slang.
   - Long transcripts (over 1,200 words) are automatically split at sentence or pause boundaries, and a built-in length-ratio guard (`40%–150%` of original length) rejects truncated or hallucinated outputs.
   - **Original is always kept**: You can toggle between **Original** and **Cleaned** text on any voice note at any time.

> **Note:** **Ollama** only serves text/chat LLM endpoints  and does **not** natively run Whisper audio transcription . Use **Speaches** or **`whisper.cpp`** for Stage 1 transcription, and **Ollama** (or **LM Studio**) for Stage 2 de-mumbling.

---

## What Is Supported

- **Supported Messages & Formats**: **Voice notes only** (typically `.opus`, `.ogg`, `.oga`, or `.m4a`/`.aac`/`.amr` on older/iOS backups). Regular audio/music attachments are not transcribed in the UI or batch jobs.
- **Languages**: `Auto detect` plus 15 explicit language codes:
  `ar` (Arabic), `de` (German), `en` (English), `es` (Spanish), `fr` (French), `it` (Italian), `ja` (Japanese), `ko` (Korean), `nl` (Dutch), `pl` (Polish), `pt` (Portuguese), `ru` (Russian), `tr` (Turkish), `uk` (Ukrainian), `zh` (Chinese).
    - Actual language support depends on the system you choose to host.
- **STT Servers (Stage 1)**: Any OpenAI-compatible `/v1/audio/transcriptions` endpoint, including **Speaches**, **`whisper.cpp` (`whisper-server`)**, and **LocalAI**.
- **Cleanup LLM Servers (Stage 2)**: Any OpenAI-compatible `/v1/chat/completions` endpoint, including **Ollama**, **LM Studio**, and **LocalAI**.
- **Authentication & Security**: Optional Bearer API key (masked in the UI). Both `http://` and `https://` URLs are supported; redirects on transcription/cleanup requests and cloud metadata/link-local IPs are blocked.

---

## Recommendations

Please note that not all recommendations have been tested. Feedback is welcome!

### Docker

| Environment | Stage 1 (STT Server & Model) | Stage 2 (Cleanup LLM & Model) | Why |
| :--- | :--- | :--- | :--- |
| **NVIDIA GPU** *(Best speed & accuracy)* | **Speaches** (`latest-cuda`)<br>`nvidia/parakeet-tdt-0.6b-v3` or `Systran/faster-whisper-large-v3-turbo` | **Ollama**<br>`qwen3:8b` *(non-thinking / `Qwen3-4B-Instruct`)* or `eurollm:9b` *(European languages)* | Fast GPU inference, native `.opus` decoding, and automatic idle model unloading. |
| **Mid-Range (AMD, Intel Arc & Intel iGPU)** | **LocalAI** (`latest-gpu-vulkan`, `latest-gpu-intel`, or `latest-gpu-hipblas`)<br>`parakeet-cpp-tdt-0.6b-v3-silero-vad` *(recommended — fastest & best accuracy)* or `ggml-large-v3-turbo-q8_0` *(Whisper alternative)* | **LocalAI** (same container) or **Ollama**<br>`Qwen3-4B-Instruct` / `gemma-3-4b-it` (4–6 GB VRAM) or `Qwen3-8B` / `EuroLLM-9B-Instruct` (8 GB+ VRAM) | Tested on mid-range hardware (e.g., Intel 8th-gen i3 iGPU): Parakeet TDT + Silero VAD leads in speed and accuracy, with 8-bit quantized Whisper Turbo as a strong fallback. |
| **CPU-only / Mini-PC / NAS** | **Speaches** (`latest-cpu`)<br>`Systran/faster-whisper-small` (or `base` / `tiny` in `int8`) | **Ollama**<br>`EuroLLM-1.7B-Instruct` *(European languages, ~1.8 GB RAM)* or `Qwen3-4B-Instruct` *(~3.5 GB RAM)*, or skip Stage 2 | Runs smoothly on modern CPUs without a GPU and frees RAM when idle. |

### Native Desktop (No Docker)

| Environment | Stage 1 (STT Server & Model) | Stage 2 (Cleanup LLM & Model) | Why |
| :--- | :--- | :--- | :--- |
| **Windows GPU (NVIDIA, AMD & Intel)** *(Easiest)* | **[`whisper.cpp`](https://github.com/ggml-org/whisper.cpp) (`whisper-server.exe`)** *(prebuilt CUDA or Vulkan `.zip`)* + `ffmpeg`<br>`ggml-large-v3-turbo-q8_0.bin` or `ggml-small-q5_0.bin` | **Ollama for Windows** or **LM Studio**<br>`Qwen3-4B-Instruct` / `gemma-3-4b-it` (4–6 GB VRAM) or `Qwen3-8B` / `EuroLLM-9B-Instruct` (8 GB+ VRAM) | Prebuilt Windows binaries with CUDA/Vulkan acceleration; no Docker or Python required. |
| **Apple Silicon** *(macOS — Native Metal)* | **[`whisper.cpp`](https://github.com/ggml-org/whisper.cpp) (`whisper-server`)** (`brew install whisper-cpp ffmpeg`)<br>`ggml-large-v3-turbo-q5_0.bin` or `ggml-small-q5_0.bin` | **Ollama** or **LM Studio** (native macOS)<br>`Qwen3-4B-Instruct` / `gemma-3-4b-it` or `EuroLLM-9B-Instruct` | Pre-built Apple Metal GPU acceleration via Homebrew (Docker on macOS cannot pass through Metal GPUs). |
| **Old Hardware / Minimal Footprint** | **[`whisper.cpp`](https://github.com/ggml-org/whisper.cpp) (`whisper-server`)**<br>`ggml-small-q5_0.bin` or `ggml-base.bin` | Skip Stage 2 | Single native C++ binary with quantized models and minimal RAM overhead. |

---

## Quick Setup Examples

Please note that the following are only quick guides. For the complete setup, please check out the documentation of the solution you have chosen.

### Stage 1: Speaches (Recommended — NVIDIA GPU & CPU)

[Speaches](https://github.com/speaches-ai/speaches) is a single Docker container that serves both `faster-whisper` and **NVIDIA Parakeet** models behind an OpenAI-compatible `/v1/audio/transcriptions` API, decodes `.opus` natively, and automatically unloads models from memory when idle.

**With an NVIDIA GPU:**
```bash
docker run -d --name speaches -p 8000:8000 --gpus all \
  ghcr.io/speaches-ai/speaches:latest-cuda
```

**CPU-only (no GPU required):**
```bash
docker run -d --name speaches -p 8000:8000 \
  ghcr.io/speaches-ai/speaches:latest-cpu
```

In `wab-viewer` **Settings → Voice Transcription**:
- **STT Server URL**: `http://localhost:8000`
- **STT Model**: `Systran/faster-whisper-small` (CPU) or `nvidia/parakeet-tdt-0.6b-v3` (NVIDIA GPU)

> **Docker-to-Docker Networking:** If `wab-viewer` itself is running inside Docker, `localhost` refers to the `wab-viewer` container, not your host machine. Use `http://host.docker.internal:8000` (with `extra_hosts: ["host.docker.internal:host-gateway"]` on Linux), or place both services on the same Docker network and use `http://speaches:8000`.

---

### Stage 1: LocalAI (AMD, Intel Arc & Integrated GPUs)

[LocalAI](https://localai.io/) provides pre-built Docker images with GPU acceleration for non-NVIDIA and mid-range hardware and can serve both Stage 1 (Parakeet / Whisper STT) and Stage 2 (Cleanup LLM) from a single container:

**Universal Vulkan (AMD Radeon, Intel Arc & Intel integrated GPUs):**
```bash
docker run -d --name localai -p 8080:8080 \
  --device=/dev/dri \
  -v localai-models:/models \
  localai/localai:latest-gpu-vulkan
```

*(For dedicated backend images, use `localai/localai:latest-gpu-intel` for Intel oneAPI/SYCL with `--device=/dev/dri`, or `localai/localai:latest-gpu-hipblas` for AMD ROCm with `--device=/dev/kfd --device=/dev/dri`.)*

1. Open `http://localhost:8080` in your browser, go to the **Model Gallery**, and install a Stage 1 STT model:
   - **`parakeet-cpp-tdt-0.6b-v3-silero-vad`** *(Recommended)*: Best overall speed and accuracy on mid-range GPUs and integrated graphics (tested on Intel 8th-gen i3 iGPU).
   - **`ggml-large-v3-turbo-q8_0`**: Strong Whisper alternative if you need broader language coverage or prefer Whisper's output style (use `whisper-small` / `whisper-base` for very constrained VRAM).
   - *(Optional Stage 2)* If you also want LocalAI to run de-mumbling cleanup in the same container, install a lightweight quantized GGUF chat model from the gallery (e.g., `Qwen3-4B-Instruct` or `gemma-3-4b-it` for 4–6 GB VRAM, `EuroLLM-1.7B-Instruct` for ~1.8 GB RAM on European-language CPU setups, or `EuroLLM-9B-Instruct` / `Qwen3-8B` for 8 GB+ VRAM).
     - **Memory tip:** Because `wab-viewer` chunks long transcripts at 1,200 words (~1,800 tokens), cap `context_size: 4096` in your LocalAI model YAML (`parameters.context_size: 4096`) to avoid allocating gigabytes of unused KV-cache in shared system RAM. (Avoid `2048` or smaller, which can overflow a 1,200-word chunk + output.)
2. In `wab-viewer` **Settings → Voice Transcription**:
   - **STT Server URL**: `http://localhost:8080`
   - **STT Model**: Enter the installed model name (e.g., `parakeet-cpp-tdt-0.6b-v3-silero-vad` or `ggml-large-v3-turbo-q8_0`), or leave blank if aliased to `whisper-1`.
   - *(Optional Stage 2)* **LLM Server URL**: `http://localhost:8080`, **Cleanup Model**: your installed chat model name.

---

### Stage 1: `whisper.cpp` (Windows GPU, Apple Silicon & Native C++ Alternative)

If you are on **Windows** (with an NVIDIA, AMD, or Intel GPU), **Apple Silicon (macOS)**, or prefer a standalone native binary without Docker or Python ML dependencies, use `whisper-server` from [`ggml-org/whisper.cpp`](https://github.com/ggml-org/whisper.cpp):

**Windows (prebuilt CUDA or Vulkan binaries):**
1. Download the prebuilt CUDA (NVIDIA) or Vulkan (AMD / Intel / universal) `.zip` archive from [`ggml-org/whisper.cpp` Releases](https://github.com/ggml-org/whisper.cpp/releases) and extract it. *(Note: `ggml-org/whisper.cpp` often attaches Windows binaries only to **Pre-release** CI builds rather than tagged source-only releases—look for the latest **Pre-release** entry with `.zip` assets.)*
2. Install `ffmpeg` so `whisper-server.exe` can decode `.opus` voice notes (e.g., `winget install Gyan.FFmpeg` or `scoop install ffmpeg`).
3. Download a GGML model from [`whisper.cpp/models`](https://github.com/ggml-org/whisper.cpp/tree/master/models): grab `download-ggml-model.cmd`, run it with your chosen model (e.g., `download-ggml-model.cmd large-v3-turbo-q8_0` or `small-q5_0`), and copy the resulting `.bin` file into your `whisper-server.exe` folder (e.g., `models\`), then start the server:
   ```powershell
   whisper-server.exe `
     --model models\ggml-large-v3-turbo-q8_0.bin `
     --host 127.0.0.1 `
     --port 8080 `
     --convert `
     --inference-path "/v1/audio/transcriptions"
   ```

**macOS (Apple Silicon — Metal GPU acceleration):**
```bash
brew install whisper-cpp ffmpeg
whisper-server \
  --model models/ggml-small-q5_0.bin \
  --host 127.0.0.1 \
  --port 8080 \
  --convert \
  --inference-path "/v1/audio/transcriptions"
```

- **`--convert` is required for WhatsApp voice notes**: WhatsApp stores voice notes as `.opus`/`.ogg` files. Make sure `ffmpeg` is installed and pass `--convert` (or build `whisper.cpp` with `WHISPER_FFMPEG=ON`) so `whisper-server` can decode them.
- **Settings in `wab-viewer`**:
  - **STT Server URL**: `http://localhost:8080` (or `http://localhost:8080/inference` if you omit `--inference-path`).
  - **STT Model**: Leave blank (`whisper-server` loads its model at startup and ignores the `model` field; `wab-viewer` defaults to `whisper-1`).

---

### Stage 1: `parakeet.cpp` (`parakeet-server` — Native Desktop Alternative)

If you want to run NVIDIA Parakeet natively on desktop without Docker:
1. Build or download **`parakeet-server`** from `parakeet.cpp` and start it on e.g. `http://127.0.0.1:8080`.
2. Install **`ffmpeg`** on your system `PATH` (e.g. `scoop install ffmpeg` or `winget install Gyan.FFmpeg` on Windows, `brew install ffmpeg` on macOS).
3. Because `parakeet-server` only accepts WAV uploads, `wab-viewer` includes **Convert Audio to WAV** (set to **Auto** by default, or **Always** to skip the initial probe) in **Settings → Voice Transcription**, which automatically transcodes `.opus`/`.m4a` voice notes to 16 kHz mono WAV via `ffmpeg` before uploading.

---

### Stage 2: Ollama (Optional De-Mumbling LLM)

[Ollama](https://ollama.com/) makes running a lightweight local LLM for Stage 2 cleanup straightforward:

1. Install Ollama and pull a compact instruction-following model:
   ```bash
   # Lightweight / European-language CPU-friendly (~1.8 GB RAM)
   ollama pull hf.co/utter-project/EuroLLM-1.7B-Instruct-GGUF:Q4_K_M

   # Balanced general / multilingual (~3.5–3.7 GB RAM)
   ollama pull gemma3:4b
   # Or Qwen3-4B-Instruct (prefer non-thinking Instruct variants to avoid reasoning latency)
   ```
   *(Tip: Set `OLLAMA_CONTEXT_LENGTH=4096` on the Ollama server so it doesn't allocate excessive KV-cache RAM for long contexts.)*
2. Verify Ollama is running (by default it listens on `http://localhost:11434`).
3. In `wab-viewer` **Settings → Voice Transcription → Stage 2 — Cleanup / De-mumbling**:
   - Turn **Enable cleanup / de-mumbling** **On**.
   - **LLM Server URL**: `http://localhost:11434`
   - **Cleanup Model**: `gemma3:4b` (or your pulled model name)
   - Click **Test Cleanup LLM** to verify connectivity.

*(Prefer **LM Studio**? Start its local server on `http://localhost:1234` and enter that URL with your loaded model's name.)*

---

## Configuring `wab-viewer`

Open **Settings** (gear icon) and scroll to **Voice Transcription**:

1. **Master Switch**: Toggle **Voice Transcription** to **On**.
2. **Stage 1 — Speech-to-Text (STT)**:
   - **STT Server URL**: Base URL (e.g., `http://localhost:8000`) or full endpoint URL (e.g., `http://localhost:8080/inference`).
   - **API Key (optional)**: Bearer token if your server requires authentication.
   - **STT Model (optional)**: Model identifier (defaults to `whisper-1` when left blank).
   - **Default Language**: `Auto detect` or a fixed language code.
   - **Default Vocabulary Hint**: Comma-separated names, acronyms, or local slang to guide Whisper spelling (e.g., `Alice, Bob, Kubernetes, OAuth`).
   - **Read Timeout (seconds)**: Request timeout (`5`–`3600`, default `300`). Increase if transcribing very long voice notes on CPU.
   - Click **Test STT Connection** to verify the server responds.
3. **Stage 2 — Cleanup / De-mumbling (Optional)**:
   - Toggle **Enable cleanup / de-mumbling** to **On**.
   - Configure **LLM Server URL**, optional **API Key**, and **Cleanup Model**, then click **Test Cleanup LLM**.
4. **Transcription Schedule & Task Log (Optional)**:
   - Toggle **Transcription Schedule** to **On** to restrict automatic background transcriptions for flagged chats to a quiet window (e.g., `02:00` – `06:00` overnight, or overnight wrap-around windows like `22:00` – `06:00` on selected days of the week).
   - Click **Run flagged chats now** to trigger an immediate sweep across all auto-transcribe chats without waiting for the next window.
   - Review the **Transcription Task Log** to inspect manual, automatic, and scheduled runs and click **Retry** (or **Retry failed**) on any failed, partial, or cancelled task.

---

## Using Voice Transcription in Chats

- **Transcribe a Single Voice Note**: Click the microphone icon beside any voice note player. *(If voice transcription is not configured yet, playing a voice note shows a muted microphone icon with a quick **Open Settings →** link.)*
- **Word-Synced Playback & Seeking**: While playing a transcribed voice note, spoken words highlight in real time. Click any word in the transcript to jump the audio player to that exact moment.
- **Switch Views & Actions**:
  - Toggle **Original** / **Cleaned** when Stage 2 cleanup has been run.
  - Use **Clean up** on an individual transcript, **Copy**, **Re-transcribe**, or **Delete**.
- **Per-Chat Drawer (`⋮` Menu → Voice transcription)**:
  - View **Transcribed / Pending / Not archived** counts and an archived-only coverage progress bar (only counting voice notes actually archived on disk).
  - Batch-transcribe all pending archived voice notes (**Transcribe pending**), retry failed notes (**Retry failed**), or batch-clean existing transcripts (**De-mumble transcripts**) in the background with a live progress bar, **Pause / Resume**, and **Cancel** controls.
  - Enable **Keep chat transcribed automatically** to automatically transcribe new archived voice notes whenever future archives update the chat (respecting the transcription schedule window if enabled in Settings).
  - Enable **Auto de-mumble transcripts** so new transcriptions in that chat are cleaned automatically.
  - Set a per-chat **Language override** and **Names / dialect / slang hint** (overrides global defaults for that chat).
- **Full-Text Search**: Transcribed voice notes are automatically indexed in `wab-viewer` search (using the **Cleaned** text if available, otherwise **Original**). Clicking a voice-note search result jumps to the message and highlights the matching snippet.

---

## Privacy, Storage & Deduplication

- **Local Persistence**: All transcripts and per-chat preferences are stored locally in `.wa_viewer.db`. Running `wab-viewer --rescan` or clearing the FTS search index preserves your saved transcriptions and marks them for re-indexing.
- **Content-Addressed Deduplication**: If the exact same audio file (`archive_path`) appears in another message, `wab-viewer` reuses the existing transcription instead of re-running the AI model.
- **Deleting Transcripts**: You can delete individual transcripts, clear all transcripts in a specific chat from the **Voice transcription** drawer, or wipe all saved transcriptions across every chat from **Settings → Clear all transcribed text**.

---

## Troubleshooting & Tips

- **`STT server rejected .opus audio (HTTP 400/415)`**
  - Your STT server cannot decode WhatsApp's `.opus`/`.ogg` container directly. Use **Speaches**, or start `whisper.cpp` (`whisper-server`) with `--convert` and `ffmpeg` available in `PATH`.
- **Connection refused when running in Docker**
  - `http://localhost:...` inside a Docker container points to the container itself. Use `http://host.docker.internal:<port>` or the service's Docker network name.
- **Mixed languages or short clips misdetected**
  - If `Auto detect` guesses the wrong language on 2–3 second voice notes, set **Language override** in the chat's **Voice transcription** drawer (or set **Default Language** in Settings).
- **Names or technical terms misspelled**
  - Add common contact names, nicknames, or jargon to **Names / dialect / slang hint** in the per-chat drawer or **Default Vocabulary Hint** in Settings.

---

## Navigation

- **Back**: [Viewer Guide](index.md)
- **Home**: [Main Project Readme](../../README.md)
