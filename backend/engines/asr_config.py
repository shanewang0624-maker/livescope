"""Device-specific compute settings for the bundled faster-whisper worker."""


def compute_type_for_device(device):
    if device == "cuda":
        return "float16"
    if device == "cpu":
        return "int8"
    raise ValueError("转写设备配置无效，请选择 CPU 或 NVIDIA GPU")
