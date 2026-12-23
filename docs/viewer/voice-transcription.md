[← Back to Main Readme](https://github.com/auanasgheps/whatsapp-backup-tools#readme) • [Viewer Guide](index.md) • [Archiver Guide](../archiver/index.md) • [Sweeper Guide](../sweeper/index.md)

# Voice Note Transcription & AI Summary

`wab-viewer` can transcribe WhatsApp voice notes, highlight words in sync with audio playback, index transcripts for full-text search, and optionally generate concise **AI summaries** using a local LLM server.

> **100% Local** — `wab-viewer` does not bundle AI models or Python ML frameworks. Instead, it connects to any **OpenAI-compatible** server you host on your own machine or local network (such as **Speaches**, **`whisper.cpp`**, **`parakeet.cpp`**, **LocalAI**, **Ollama**, or **LM Studio**). Setting this up assumes basic familiarity with running local AI servers on your own hardware.
>
> **At a glance — how setup works:**
> 1. Install and start a local speech-to-text app on your computer or server (e.g., `whisper.cpp`, `parakeet.cpp`, or Speaches — plus optionally Ollama / LM Studio for AI summaries).
> 2. Paste its local URL (such as `http://localhost:8080`) into `wab-viewer` under **Settings → Voice & AI** and click **Test connection**.
> 3. Click the captions icon beside any voice note to transcribe it.

---

## Table of Contents

- [How It Works](#how-it-works)
- [What Is Supported](#what-is-supported)
- [Recommendations](#recommendations)
  - [Docker](#docker)
  - [Native Desktop (No Docker)](#native-desktop-no-docker)
- [Quick Setup Examples](#quick-setup-examples)
  - [Stage 1: Speaches (Recommended — NVIDIA GPU & CPU)](#stage-1-speaches-recommended-nvidia-gpu-cpu)
  - [Stage 1: LocalAI (AMD, Intel Arc & Integrated GPUs)](#stage-1-localai-amd-intel-arc-integrated-gpus)
  - [Stage 1: `whisper.cpp` (Windows GPU, Apple Silicon & Native C++ Alternative)](#stage-1-whispercpp-windows-gpu-apple-silicon-native-c-alternative)
  - [Stage 1: `parakeet.cpp` (`parakeet-server` — Native Desktop Alternative)](#stage-1-parakeetcpp-parakeet-server-native-desktop-alternative)
  - [Stage 2: Ollama (Optional AI Summary LLM)](#stage-2-ollama-optional-ai-summary-llm)
- [Configuring `wab-viewer`](#configuring-wab-viewer)
- [Using Voice Transcription in Chats](#using-voice-transcription-in-chats)
- [Privacy, Storage & Deduplication](#privacy-storage-deduplication)
- [Troubleshooting & Tips](#troubleshooting-tips)

---

## How It Works

Voice transcription uses an optional **two-stage pipeline**:

```mermaid
flowchart LR
    A["Voice Note (.opus / .m4a)"] --> B["Stage 1: STT Server<br/>/v1/audio/transcriptions"]
    B --> C["Raw Transcript<br/>+ Word Timestamps<br/>+ Replacement Rules"]
    C --> D{"Stage 2 AI Summary<br/>Enabled?"}
    D -- "No" --> E["Save & Index in<br/>.wa_viewer.db"]
    D -- "Yes" --> F["Stage 2: Summary LLM<br/>/v1/chat/completions"]
    F --> G["AI Summary<br/>(Original Kept)"]
    G --> E
```

1. **Stage 1 — Speech-to-Text (STT)** *(Required)*:
   - Sends the voice note audio file to your local STT server (converting to 16 kHz mono WAV via `ffmpeg` automatically if the server rejects `.opus`/`.m4a`).
   - Requests `verbose_json` with **word-level timestamps** and **Voice Activity Detection** (`vad_filter`) to reduce silence hallucinations, and trims or rejects Whisper repetition loops.
   - Applies any configured **Auto-corrections** while keeping word timestamps aligned.
   - Word timestamps power interactive "karaoke" highlighting during playback and let you click any word to jump directly to that moment.
2. **Stage 2 — AI Summary** *(Optional)*:
   - Sends longer raw transcripts (`>= 120` characters and `>= 20` words) to a local chat-completion LLM at low temperature (`0.2`).
   - Produces a concise summary (1–3 sentences or brief bullet points) in the original language, capturing key points, decisions, and action items.
   - Strips `<think>...</think>` blocks if a reasoning model emits them, splits transcripts over 1,200 words at sentence or pause boundaries (~900-word chunks) with a final synthesis pass, and rejects empty or runaway expanded outputs (`> 125%` of original length).
   - **Original is always kept**: You can switch between **Summary** and **Original** (with word-level audio sync and click-to-seek) on any summarized voice note at any time.

> **Note:** **Ollama** only serves text/chat LLM endpoints and does **not** natively run Whisper audio transcription. Use **Speaches**, **LocalAI**, **`whisper.cpp`**, or **`parakeet.cpp`** for Stage 1 transcription, and **Ollama** (or **LM Studio** / **LocalAI**) for Stage 2 AI summaries.

---

## What Is Supported

- **Supported Messages & Formats**: **Voice notes only** (PTT voice messages—typically `.opus`, `.ogg`, `.oga`, or `.m4a`/`.aac`/`.amr` on older/iOS backups). Regular audio/music attachments are not transcribed in the UI or batch jobs.
- **Languages**: `Auto detect` plus 15 explicit language codes:
  `ar` (Arabic), `de` (German), `en` (English), `es` (Spanish), `fr` (French), `it` (Italian), `ja` (Japanese), `ko` (Korean), `nl` (Dutch), `pl` (Polish), `pt` (Portuguese), `ru` (Russian), `tr` (Turkish), `uk` (Ukrainian), `zh` (Chinese).
  - Actual language coverage depends on the STT model you host.
- **STT Servers (Stage 1)**: Any OpenAI-compatible `/v1/audio/transcriptions` endpoint, including **Speaches**, **LocalAI**, **`whisper.cpp` (`whisper-server`)**, and **`parakeet.cpp` (`parakeet-server`)**.
- **Summary LLM Servers (Stage 2)**: Any OpenAI-compatible `/v1/chat/completions` endpoint, including **Ollama**, **LM Studio**, and **LocalAI**.
- **Authentication & Security**: Optional Bearer API key (masked in the UI). Both `http://` and `https://` URLs are supported; HTTP redirects on transcription/cleanup requests as well as cloud metadata and link-local IPs are blocked.

---

## Recommendations

Not every hardware/model combination below has been tested directly; feedback is welcome.

### Docker

| Environment | Stage 1 (STT Server & Model) | Stage 2 (Cleanup LLM & Model) | Why |
| :--- | :--- | :--- | :--- |
| **NVIDIA GPU** *(Best speed & accuracy)* | **Speaches** (`latest-cuda`)<br>`nvidia/parakeet-tdt-0.6b-v3` or `Systran/faster-whisper-large-v3-turbo` | **Ollama**<br>`qwen3.5:9b` or `gemma4:12b` *(12–16 GB VRAM; disable thinking if enabled)*, `qwen3:8b` *(8 GB VRAM)*, or `eurollm:9b` *(European languages)* | Fast GPU inference, native `.opus` decoding, and automatic idle model unloading. |
| **Mid-Range (AMD, Intel Arc & Intel iGPU)** | **LocalAI** (`latest-gpu-vulkan`, `latest-gpu-intel`, or `latest-gpu-hipblas`)<br>`parakeet-cpp-tdt-0.6b-v3-silero-vad` (`q8_0` for iGPU, `f16` for small dedicated GPU) or `ggml-large-v3-turbo-q8_0` *(Whisper alternative)* | **LocalAI** (same container) or **Ollama**<br>`Qwen3-4B-Instruct-2507` *(recommended for integrated / low-end GPUs, non-thinking)* or `gemma-3-4b-it` (4–6 GB VRAM); `qwen3.5:9b` / `EuroLLM-9B-Instruct` (8–12 GB+ VRAM)<br>*Context size: `2048` or `4096`* | Tested on mid-range hardware (e.g., Intel 8th-gen i3 iGPU): Parakeet TDT + Silero VAD leads in speed and accuracy, and `Qwen3-4B-Instruct-2507` gives strong direct summaries without reasoning overhead. |
| **CPU-only / Mini-PC / NAS** | **Speaches** (`latest-cpu`)<br>`Systran/faster-whisper-small` (or `base` / `tiny` in `int8`) | Skip Stage 2 *(too slow on CPU)* | Runs smoothly on modern CPUs without a GPU and frees RAM when idle. |

### Native Desktop (No Docker)

| Environment | Stage 1 (STT Server & Model) | Stage 2 (Cleanup LLM & Model) | Why |
| :--- | :--- | :--- | :--- |
| **Windows / Desktop GPU & iGPU** *(Recommended)* | **`parakeet.cpp` (`parakeet-server`)**<br>`tdt-0.6b-v3-f16.gguf` *(dedicated GPU)* or `tdt-0.6b-v3-q8_0.gguf` *(iGPU)*<br>*or* **[`whisper.cpp`](https://github.com/ggml-org/whisper.cpp) (`whisper-server.exe`)**<br>`ggml-large-v3-turbo-q8_0.bin` or `ggml-small-q5_0.bin` | **Ollama** or **LM Studio**<br>`Qwen3-4B-Instruct-2507` *(integrated / low-end GPUs, 4–6 GB VRAM)* or `qwen3.5:9b` / `gemma4:12b` / `EuroLLM-9B-Instruct` *(8–16 GB+ VRAM)* | Fast native C++ inference with no Docker or Python required; `tdt-0.6b-v3-f16.gguf` needs only a small GPU, while `q8_0` runs smoothly on iGPUs. |
| **Apple Silicon** *(macOS — Native Metal)* | **[`whisper.cpp`](https://github.com/ggml-org/whisper.cpp) (`whisper-server`)** (`brew install whisper-cpp`)<br>`ggml-large-v3-turbo-q5_0.bin` or `ggml-small-q5_0.bin` | **Ollama** or **LM Studio** (native macOS)<br>`Qwen3-4B-Instruct-2507` *(8 GB unified memory)* or `gemma4:12b` / `qwen3.5:9b` / `EuroLLM-9B-Instruct` *(16 GB+ unified memory)* | Pre-built Apple Metal GPU acceleration via Homebrew. |
| **Low-End / CPU-only / Old Hardware** | **`parakeet.cpp` (`parakeet-server`)**<br>`tdt-0.6b-v3-q8_0.gguf` *(recommended)*<br>*or* **[`whisper.cpp`](https://github.com/ggml-org/whisper.cpp) (`whisper-server`)**<br>`ggml-small-q5_0.bin` or `ggml-base.bin` | Skip Stage 2 | `tdt-0.6b-v3-q8_0.gguf` is exceptionally fast and accurate even on CPU-only systems (tested on a 4-CPU VM with no GPU: 35s audio transcribed in ~10–15s). |

> **Parakeet vs. Whisper:** `parakeet-tdt-0.6b-v3` (`f16` uses ~1.2–1.5 GB VRAM on dedicated GPUs) is faster than Whisper Large and excels on **25 European languages** (`en`, `de`, `fr`, `it`, `es`, `pt`, `nl`, `pl`, `ru`, `uk`, etc.). For **Arabic (`ar`), Turkish (`tr`), Chinese (`zh`), Japanese (`ja`), Korean (`ko`)**, or Whisper-style **Vocabulary Hint** biasing, use **`whisper-large-v3-turbo`** (`Systran/faster-whisper-large-v3-turbo` or `ggml-large-v3-turbo-q8_0.bin`).

---

## Quick Setup Examples

These are quick-start examples. For full server options and model installation details, consult the documentation for the backend you choose.

| Platform | Stage | Setup Guide | Best For |
| :--- | :--- | :--- | :--- |
| **Docker** | Stage 1 (STT) | [Speaches](#stage-1-speaches-recommended-nvidia-gpu-cpu) | NVIDIA GPU & CPU-only servers (native `.opus`, idle unloading) |
| **Docker** | Stage 1 + Stage 2 | [LocalAI](#stage-1-localai-amd-intel-arc-integrated-gpus) | AMD, Intel Arc & integrated GPUs (Vulkan / SYCL / ROCm) |
| **Native** | Stage 1 (STT) | [`whisper.cpp`](#stage-1-whispercpp-windows-gpu-apple-silicon-native-c-alternative) | Windows GPU & Apple Silicon (Metal) standalone binary |
| **Native** | Stage 1 (STT) | [`parakeet.cpp`](#stage-1-parakeetcpp-parakeet-server-native-desktop-alternative) | Windows/Linux desktop & CPU-only speed (requires `ffmpeg`) |
| **Native / Docker** | Stage 2 (AI Summary) | [Ollama](#stage-2-ollama-optional-ai-summary-llm) *(or LM Studio)* | Optional AI summary LLM |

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

In `wab-viewer` **Settings → Voice & AI → 1. Transcription (Voice to Text)**:
- **Server URL**: `http://localhost:8000`
- **Model name (optional)**: `Systran/faster-whisper-small` (CPU) or `nvidia/parakeet-tdt-0.6b-v3` (NVIDIA GPU)

> **Docker-to-Docker Networking:** If `wab-viewer` itself is running inside Docker, `localhost` refers to the `wab-viewer` container, not your host machine. Use `http://host.docker.internal:8000` (with `extra_hosts: ["host.docker.internal:host-gateway"]` on Linux), or place both services on the same Docker network and use `http://speaches:8000`.

---

### Stage 1: LocalAI (AMD, Intel Arc & Integrated GPUs)

[LocalAI](https://localai.io/) provides pre-built Docker images with GPU acceleration for non-NVIDIA and mid-range hardware and can serve both Stage 1 (Parakeet / Whisper STT) and Stage 2 (Summary LLM) from a single container:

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
   - *(Optional Stage 2)* To run AI summaries in the same container, install a compact quantized GGUF chat model from the gallery (e.g., `Qwen3-4B-Instruct-2507` or `gemma-3-4b-it` for integrated / low-end GPUs with 4–6 GB VRAM, or `Qwen3.5-9B` / `Gemma-4-12B` / `EuroLLM-9B-Instruct` for 8–16 GB+ VRAM).
     - **Memory tip:** On mid-range hardware, set `parameters.context_size` to **`2048` or `4096`** in your LocalAI model YAML to avoid allocating gigabytes of unused KV-cache in shared system RAM (`2048` keeps memory minimal for typical voice notes; `4096` gives extra headroom for longer transcripts up to the 1,200-word chunk ceiling).
2. In `wab-viewer` **Settings → Voice & AI**:
   - **1. Transcription (Voice to Text)**: **Server URL** `http://localhost:8080`, **Model name (optional)** `parakeet-cpp-tdt-0.6b-v3-silero-vad` or `ggml-large-v3-turbo-q8_0` (or leave blank if aliased to `whisper-1`).
   - *(Optional)* **2. AI Summary (Optional)**: **Server URL** `http://localhost:8080`, **Model name**: your installed chat model name.

---

### Stage 1: `whisper.cpp` (Windows GPU, Apple Silicon & Native C++ Alternative)

If you are on **Windows** (with an NVIDIA, AMD, or Intel GPU), **Apple Silicon (macOS)**, or prefer a standalone native binary without Docker or Python ML dependencies, use `whisper-server` from [`ggml-org/whisper.cpp`](https://github.com/ggml-org/whisper.cpp):

**Windows (prebuilt CUDA or Vulkan binaries):**
1. Download the prebuilt CUDA (NVIDIA) or Vulkan (AMD / Intel / universal) `.zip` archive from [`ggml-org/whisper.cpp` Releases](https://github.com/ggml-org/whisper.cpp/releases) and extract it. *(Note: `ggml-org/whisper.cpp` often attaches Windows binaries only to **Pre-release** CI builds rather than tagged source-only releases—look for the latest **Pre-release** entry with `.zip` assets.)*
2. Install `ffmpeg` on `PATH` (e.g., `winget install Gyan.FFmpeg` or `scoop install ffmpeg`) so `whisper-server.exe` (or `wab-viewer`) can decode `.opus` voice notes.
3. Download a GGML model from [`whisper.cpp/models`](https://github.com/ggml-org/whisper.cpp/tree/master/models): grab `download-ggml-model.cmd`, run it with your chosen model (e.g., `download-ggml-model.cmd large-v3-turbo-q8_0` or `small-q5_0`), copy the `.bin` file into `models\`, and start the server:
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

- **Handling `.opus` / `.m4a` voice notes**: Pass `--convert` with `ffmpeg` installed (or build `whisper.cpp` with `WHISPER_FFMPEG=ON`) so `whisper-server` decodes them directly. Even if `--convert` is omitted, `wab-viewer`'s **Convert Audio to WAV** setting (`Auto` by default) will automatically transcode voice notes via `ffmpeg` on the first `400`/`415` rejection.
- **Settings in `wab-viewer` (Settings → Voice & AI → 1. Transcription (Voice to Text))**:
  - **Server URL**: `http://localhost:8080` (or `http://localhost:8080/inference` if you omit `--inference-path`).
  - **Model name (optional)**: Leave blank (`whisper-server` loads its model at startup and ignores the `model` field; `wab-viewer` sends `whisper-1`).

---

### Stage 1: `parakeet.cpp` (`parakeet-server` — Native Desktop Alternative)

To run NVIDIA Parakeet natively on desktop without Docker:

1. Build or download **`parakeet-server`** from `parakeet.cpp` and start it (e.g., on `http://127.0.0.1:8080`) with:
   - `tdt-0.6b-v3-q8_0.gguf` for **CPU-only / low-end devices / iGPUs** (transcribes 35s of audio in ~10–15s on a 4-CPU VM without a GPU).
   - `tdt-0.6b-v3-f16.gguf` for **GPU users** (only a small GPU is needed).
2. Install **`ffmpeg`** on your system `PATH` (e.g., `scoop install ffmpeg` or `winget install Gyan.FFmpeg` on Windows, `brew install ffmpeg` on macOS).
3. Because `parakeet-server` accepts WAV uploads only, `wab-viewer` includes **Convert Audio to WAV** in **Settings → Voice & AI**. With **Auto (only when needed)** (the default), `wab-viewer` automatically transcodes `.opus`/`.m4a` voice notes to 16 kHz mono WAV via `ffmpeg` after the first rejection and caches that behavior for the session; set it to **Always convert** to skip the initial probe.

---

### Stage 2: Ollama (Optional AI Summary LLM)

[Ollama](https://ollama.com/) makes running a lightweight local LLM for Stage 2 AI summaries straightforward:

1. Install Ollama and pull a compact instruction-following model:
   ```bash
   # Integrated / low-end GPU (recommended non-thinking Instruct variant)
   ollama pull qwen3:4b-instruct-2507-q4_K_M

   # Balanced general / multilingual (~3.5–3.7 GB RAM)
   ollama pull gemma3:4b

   # High-end / dedicated GPU (8–16 GB+ VRAM; disable thinking if enabled by default)
   # ollama pull qwen3.5:9b
   # ollama pull gemma4:12b   # 12–16 GB VRAM
   ```
   *(Tip: On mid-range GPUs/iGPUs, set `OLLAMA_CONTEXT_LENGTH=2048` or `4096` on the Ollama server so it does not allocate excessive KV-cache RAM for long contexts.)*
2. Verify Ollama is running (by default it listens on `http://localhost:11434`).
3. In `wab-viewer` **Settings → Voice & AI → 2. AI Summary (Optional)**:
   - Turn **Enable AI summary** **On**.
   - **Server URL**: `http://localhost:11434`
   - **Model name**: `gemma3:4b` (or your pulled model name)
   - Click **Test connection** to verify connectivity.

*(Prefer **LM Studio**? Start its local server on `http://localhost:1234` and enter that URL with your loaded model's name.)*

---

## Configuring `wab-viewer`

Open **Settings** (gear icon) and use the **Voice & AI** and **Schedule & Tasks** tabs:

### Settings → Voice & AI

1. **Master Switch**: Toggle **Voice Transcription** to **On**.
2. **1. Transcription (Voice to Text)**:
   - **Server URL**: Base URL (e.g., `http://localhost:8000`), `/v1` prefix, or full endpoint URL (e.g., `http://localhost:8080/inference`).
   - **Model name (optional)**: Model identifier (defaults to `whisper-1` when left blank).
   - **API Key (optional)**: Bearer token if your server requires authentication.
   - **Default Language**: `Auto detect` or a fixed language code.
   - **Convert Audio to WAV**: Requires `ffmpeg` on `PATH` (`wab-viewer` shows a warning if `ffmpeg` is missing):
     - **Auto (only when needed)** *(default)*: Sends the original audio first, transcodes to 16 kHz mono WAV on HTTP `400`/`415`, and remembers WAV-only endpoints for the session.
     - **Always convert**: Always transcodes non-WAV audio to WAV before uploading.
     - **Off**: Always sends the original file as-is.
   - **Timeout (seconds)**: Request timeout (`5`–`3600`, default `300`). Increase if transcribing long voice notes on CPU.
   - **Custom vocabulary (optional)**: Comma-separated names, acronyms, or local slang to guide Whisper spelling (e.g., `Alice, Bob, abbreviations`).
   - **Auto-corrections**: Deterministic find-and-replace fixes applied after transcription (one rule per line; `#` lines are comments, up to 500 rules):
     - Plain text: `jon -> John` (case-insensitive, with automatic word boundaries on word characters).
     - Regex: `re:\bteam\b -> Team`.
   - **Show text as it transcribes**: **Off** by default. Toggle **On** to display partial text in real time while transcribing visible voice notes (requires a streaming-compatible STT server/model such as Speaches or OpenAI; keep **Off** for `parakeet.cpp`, LocalAI `parakeet-cpp`, or `whisper.cpp` models that do not support streaming).
   - Click **Test connection** to verify the server responds and confirm the configured model is available.
3. **2. AI Summary (Optional)**:
   - Toggle **Enable AI summary** to **On**.
   - Configure **Server URL**, **Model name**, and optional **API Key (optional)**, then click **Test connection**.

### Settings → Schedule & Tasks

1. **Transcription Schedule (Optional)**:
   - Toggle **Transcription Schedule** to **On** to restrict automatic background runs for auto-transcribe chats to a quiet window (default `02:00` – `06:00`, supporting overnight wrap-around windows such as `22:00` – `06:00`) on selected **Active Days** (`Mon`–`Sun`).
   - When the schedule is **Off**, auto-transcribe chats run whenever a future archive updates the database. When **On**, automatic runs start only inside the active window (and pause automatically if the window closes mid-batch).
   - View the live window status and auto-transcribe chat count, or click **Run auto-transcribe now** to trigger an immediate sweep across all auto-transcribe chats.
2. **Transcription history**:
   - Inspect `Manual`, `Auto`, `Scheduled`, and `Retry` runs along with their status (`Running`, `Paused`, `Completed`, `Partial`, `Failed`, `Cancelled`).
   - Click **Retry** on an individual run (or **Retry failed** to retry all failed/partial/cancelled runs), **Refresh**, or **Clear history**.

---

## Using Voice Transcription in Chats

- **Transcribe a Single Voice Note**: Click the captions icon beside any archived voice note player. *(If voice transcription is not configured yet, the icon appears muted; hovering or focusing it shows a quick **Open Settings →** link, and clicking it jumps directly to **Settings → Voice & AI**.)*
- **Word-Synced Playback & Seeking**: While playing a transcribed voice note, spoken words highlight in real time. Click any word in the transcript to jump the audio player to that exact moment.
- **Bubble Views & Actions**:
  - Toggle **Summary** / **Original** when Stage 2 AI Summary has been run.
  - Use **Summarize** on an individual transcript (for notes `>= 120` characters and `>= 20` words), **Copy**, **Re-transcribe**, or **Delete**.
- **Per-Chat Drawer (`⋮` Menu → Voice transcription)** *(and Toolbar Progress Pill)*:
  - View **Transcribed / Pending / Not archived** counts and an archived-only coverage progress bar (counting only voice notes archived on disk).
  - Batch-transcribe pending archived voice notes (**Transcribe pending**), retry failed notes (**Retry failed**), or batch-summarize existing transcripts (**Summarize existing transcripts**) in the background with a live progress bar, toolbar ring indicator, **Pause / Resume**, and **Cancel** controls.
  - Enable **Keep chat transcribed automatically** to transcribe new archived voice notes automatically when future archives update the chat (respecting the transcription schedule window when enabled).
  - Enable **Auto-summarize transcripts** so new eligible transcriptions in that chat are summarized automatically.
  - Set a per-chat **Language for this chat** (`Same as default`, `Auto detect`, or a specific language) and **Custom vocabulary (optional)** (overrides global defaults for that chat).
  - Add **Auto-corrections for this chat** using the same `wrong -> right` / `re:pattern -> right` syntax (applied after global **Auto-corrections**).
- **Full-Text Search & Chat Export**:
  - Transcribed voice notes are automatically indexed in `wab-viewer` search (indexing both **Original** and **Summary** text when available). Clicking a voice-note search result jumps to the message and highlights the match.
  - Static chat exports (Markdown and HTML) embed saved voice note transcripts inline.

---

## Privacy, Storage & Deduplication

- **Local Persistence**: All transcripts, task logs, and per-chat preferences are stored locally in `.wa_viewer.db`. Running `wab-viewer --rescan` or clearing the search index preserves your saved transcriptions and marks them for re-indexing.
- **Shared-File Deduplication**: If the exact same archived audio path (`archive_path`) appears in another message and matches the same STT model and language, `wab-viewer` reuses the existing transcription instead of re-running the AI model (skipped when using **Re-transcribe** or when chat-specific replacement rules are set).
- **Batch Reliability**: If a batch job hits 3 consecutive server/connection errors, a circuit breaker stops the remaining queue early so you can fix the server and resume with **Retry failed**.
- **Deleting Transcripts**: Delete individual transcripts from the message bubble, clear all transcripts in a single chat via **Clear transcribed text** in the chat drawer, or wipe every saved transcript from **Settings → Voice & AI → Clear all transcribed text**.

---

## Troubleshooting & Tips

- **`STT server rejected .opus audio (HTTP 400/415)`**
  - Your STT server cannot decode WhatsApp's `.opus`/`.ogg` container directly. Install `ffmpeg` on `PATH` and keep **Convert Audio to WAV** set to **Auto (only when needed)** (or **Always convert**), use **Speaches**, or start `whisper.cpp` (`whisper-server`) with `--convert`.
- **Warning: `ffmpeg was not found on PATH`**
  - Install `ffmpeg` (e.g., `winget install Gyan.FFmpeg` / `scoop install ffmpeg` on Windows, `brew install ffmpeg` on macOS, or your Linux package manager) and restart `wab-viewer` if you use `parakeet-server` or a `whisper-server` build without native `.opus` support.
- **Connection refused when running in Docker**
  - `http://localhost:...` inside a Docker container points to the container itself. Use `http://host.docker.internal:<port>` or the service's Docker network name.
- **Mixed languages, short clips misdetected, or repetition loops**
  - If `Auto detect` guesses the wrong language on 2–3 second voice notes—or Whisper produces a repetition loop—set **Language for this chat** in the chat's **Voice transcription** drawer (or **Default Language** in Settings), or switch to a larger STT model.
- **Names, acronyms, or recurring mistakes**
  - Add contact names, nicknames, or jargon to **Custom vocabulary (optional)** to guide Whisper, and use **Auto-corrections** / **Auto-corrections for this chat** for guaranteed deterministic corrections.
- **`STT server streaming error: ... streaming transcription unsupported`**
  - Your STT server or loaded model (for example LocalAI with `parakeet-cpp`) does not support streaming transcription. Keep **Show text as it transcribes** set to **Off** in **Settings → Voice & AI** (the default).
- **AI summary rejected as too long or empty**
  - Stage 2 rejects empty or runaway expanded summaries (`> 125%` of the original transcript) to protect against hallucination. Switch to a non-thinking Instruct model (e.g., `Qwen3-4B-Instruct-2507` or `gemma3:4b`) and make sure your LLM server context is at least `4096` tokens (`OLLAMA_CONTEXT_LENGTH=4096` or `context_size: 4096`).

---

## Navigation

- **Back**: [Viewer Guide](index.md)
- **Home**: [Main Project Readme](https://github.com/auanasgheps/whatsapp-backup-tools#readme)
