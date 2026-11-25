"""Offline ASR subprocess: one JSON request/response per line. No remote API."""
import json
import ctypes
import os
from pathlib import Path
import sys
import time
import wave

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
sys.stdout.reconfigure(encoding="utf-8")
sys.stdin.reconfigure(encoding="utf-8")
_CUDA_DLL_HANDLES = []


def add_cuda_runtime_paths():
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return
    package_root = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for package in ("cublas", "cudnn", "cuda_nvrtc", "cuda_runtime"):
        dll_dir = package_root / package / "bin"
        if dll_dir.is_dir():
            _CUDA_DLL_HANDLES.append(os.add_dll_directory(str(dll_dir)))
    for package, library in (("cublas", "cublas64_12.dll"), ("cudnn", "cudnn64_9.dll")):
        dll_path = package_root / package / "bin" / library
        if dll_path.is_file():
            _CUDA_DLL_HANDLES.append(ctypes.WinDLL(str(dll_path)))


def find_local_model():
    explicit = os.environ.get("LIVE_TRANSCRIBE_MODEL_DIR")
    if explicit:
        candidate = Path(explicit)
        if (candidate / "model.bin").is_file():
            return candidate
        raise RuntimeError("指定的本地语音模型目录不完整")
    # The launcher stores persistent models beside the app checkout. Search
    # that sibling directory before falling back to the Hugging Face cache.
    for models in (Path(__file__).resolve().parent / "models", Path(__file__).resolve().parent.parent / "models", Path(r"D:\抖音直播监控台\models")):
        candidate = models / "whisper-large-v3-turbo"
        if all((candidate / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json")):
            return candidate
    hub = Path(os.environ.get("HF_HUB_CACHE", str(Path.home() / ".cache/huggingface/hub")))
    for candidate in sorted((hub / "models--Systran--faster-whisper-large-v3-turbo/snapshots").glob("*")):
        if all((candidate / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json")):
            return candidate
    raise RuntimeError("未找到已下载的 Whisper large-v3-turbo 模型；请在本机安装模型后重试")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--check-cuda-qwen":
        try:
            import torch
            if not torch.cuda.is_available():
                raise RuntimeError("没有检测到可用的 NVIDIA CUDA 设备")
            print(json.dumps({"ok": True, "devices": torch.cuda.device_count()}), flush=True)
            return 0
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)[:240]}, ensure_ascii=False), flush=True)
            return 1
    if len(sys.argv) > 1 and sys.argv[1] == "--check-cuda":
        try:
            add_cuda_runtime_paths()
            import ctranslate2
            devices = ctranslate2.get_cuda_device_count()
            if devices < 1:
                raise RuntimeError("没有检测到可用的 NVIDIA CUDA 设备")
            print(json.dumps({"ok": True, "devices": devices}), flush=True)
            return 0
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)[:240]}, ensure_ascii=False), flush=True)
            return 1
    model = None
    processor = None
    engine = os.environ.get("LIVE_TRANSCRIBE_ENGINE", "whisper").strip().lower() or "whisper"
    for line in sys.stdin:
        try:
            request = json.loads(line)
            path = Path(request["path"])
            if not path.is_file() or path.suffix.lower() != ".wav":
                raise ValueError("音频片段不存在或格式不正确")
            began = time.monotonic()
            device = os.environ.get("LIVE_TRANSCRIBE_DEVICE", "cpu").strip().lower() or "cpu"
            if engine in {"qwen3-asr-0.6b", "qwen3-asr-1.7b"}:
                if model is None:
                    import torch
                    from transformers import AutoModelForMultimodalLM, AutoProcessor
                    torch.set_num_threads(max(1, int(os.environ.get("LIVE_ASR_CPU_THREADS", "2"))))
                    try:
                        torch.set_num_interop_threads(1)
                    except RuntimeError:
                        pass
                    model_dir = Path(os.environ.get("LIVE_QWEN_ASR_MODEL_DIR", "")).resolve()
                    if "qwen3-asr-1.7b" not in str(model_dir).lower() or not (model_dir / "model.safetensors").is_file():
                        raise RuntimeError("未找到匹配的 Qwen3-ASR-1.7B 本地模型；原音频片段已保留")
                    config = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
                    if config.get("model_type") != "qwen3_asr" or "Qwen3ASRForConditionalGeneration" not in config.get("architectures", []):
                        raise RuntimeError("模型目录不是兼容的 Qwen3-ASR-1.7B；原音频片段已保留")
                    processor = AutoProcessor.from_pretrained(model_dir, local_files_only=True)
                    dtype = torch.float16 if device == "cuda" else torch.float32
                    target = "cuda:0" if device == "cuda" else "cpu"
                    model = AutoModelForMultimodalLM.from_pretrained(
                        model_dir, dtype=dtype, device_map=target, local_files_only=True)
                    model_display = f"Qwen3-ASR-1.7B / {device.upper()} {str(dtype).replace('torch.', '').upper()}"
                inputs = processor.apply_transcription_request(audio=str(path), language="Chinese").to(model.device, model.dtype)
                generated = model.generate(**inputs, max_new_tokens=512)
                generated = generated[:, inputs["input_ids"].shape[1]:]
                text = processor.decode(generated, return_format="transcription_only")[0].strip()
                with wave.open(str(path), "rb") as audio:
                    duration = audio.getnframes() / audio.getframerate()
                result = [{"start": 0.0, "end": round(duration, 3), "text": text}] if text else []
                output = {"ok": True, "segments": result, "duration": round(duration, 3), "model": model_display, "elapsed_seconds": round(time.monotonic()-began, 3)}
            else:
                add_cuda_runtime_paths()
                from faster_whisper import WhisperModel
                from asr_config import compute_type_for_device
                model_dir = find_local_model()
                cpu_threads = max(1, int(os.environ.get("LIVE_ASR_CPU_THREADS", "2")))
                compute_type = compute_type_for_device(device)
                try:
                    model = WhisperModel(str(model_dir), device=device, compute_type=compute_type,
                        cpu_threads=cpu_threads, num_workers=1, local_files_only=True)
                except Exception as exc:
                    if device == "cuda":
                        raise RuntimeError("NVIDIA GPU 转写启动失败。请确认已安装兼容的 NVIDIA 驱动、CUDA 12 和 cuDNN 9 运行库；原音频片段已保留。") from exc
                    raise
                model_label = model_dir.name.lower().replace("faster-whisper-", "").replace("whisper-", "")
                model_display = f"Whisper {model_label} / {device.upper()} {compute_type.upper()}"
                segments, info = model.transcribe(str(path), language="zh", beam_size=3, best_of=3, temperature=0,
                    repetition_penalty=1.05, no_repeat_ngram_size=3,
                    compression_ratio_threshold=2.0, log_prob_threshold=-0.8,
                    no_speech_threshold=0.6,
                    vad_filter=True, condition_on_previous_text=False,
                    initial_prompt=("普通话服装直播。澳毛、羊毛、羊绒、纱线、裙子、版型、尺码、面料、针织、"
                        "门襟、大翻领、兜帽、裸穿、松紧腰、下摆、腰身、米灰色、卡其色、洋气、时髦、摩登、"
                        "山本耀司、颗粒绒、摇粒绒、一百零五、一百一十五、一百三十五、一百四十、172。"),
                    vad_parameters={"min_silence_duration_ms": 500})
                result = []
                for seg in segments:
                    text = seg.text.strip()
                    no_speech = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
                    avg_logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
                    if no_speech >= 0.75 and avg_logprob <= -1.0:
                        continue
                    if text:
                        result.append({"start": round(seg.start, 3), "end": round(seg.end, 3), "text": text})
                output = {"ok": True, "segments": result, "duration": round(info.duration, 3), "model": model_display, "elapsed_seconds": round(time.monotonic()-began, 3)}
        except Exception as exc:
            # Errors contain local model/setup information only, never stream URLs.
            output = {"ok": False, "error": str(exc)[:300], "type": type(exc).__name__}
        print(json.dumps(output, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    raise SystemExit(main() or 0)
