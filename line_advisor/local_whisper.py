from dataclasses import dataclass
from os import environ
from pathlib import Path
import subprocess
import wave

MAX_AUDIO_SECONDS = 30 * 60
MAX_TRANSCRIPT = 24_000
MAX_AUDIO_BYTES = 32 * 1024 * 1024
DEMUXERS = "wav,mp3,mov,aac,ogg,flac,caf,amr,matroska,webm"
PROMPT = "以下是繁體中文的金融研究會議記錄。輝達、資料中心、營收、毛利。"


class TranscriptionError(Exception):
    pass


@dataclass(frozen=True)
class Transcription:
    text: str
    model: str


class LocalWhisper:
    def __init__(self, *, binary: Path = Path("/opt/homebrew/bin/whisper"), checkpoint: Path | None = None,
                 ggml_binary: Path = Path("/opt/homebrew/bin/whisper-cli"), ggml_model: Path | None = None,
                 ffmpeg: Path = Path("/opt/homebrew/bin/ffmpeg")):
        self.binary, self.ggml_binary, self.ffmpeg = binary, ggml_binary, ffmpeg
        self.checkpoint = checkpoint or Path.home() / ".cache/whisper/large-v3-turbo.pt"
        self.ggml_model = ggml_model or Path.home() / "Models/whisper.cpp/ggml-large-v3-turbo-q5_0.bin"

    @classmethod
    def configured(cls):
        local = environ.get("LINE_WHISPER_CHECKPOINT")
        compact = environ.get("LINE_WHISPER_GGML_MODEL")
        return cls(checkpoint=Path(local) if local else None, ggml_model=Path(compact) if compact else None)

    def available(self) -> bool:
        return self.ffmpeg.is_file() and ((self.binary.is_file() and self.checkpoint.is_file())
                                          or (self.ggml_binary.is_file() and self.ggml_model.is_file()))

    def transcribe(self, source: Path) -> Transcription:
        if not self.available():
            raise TranscriptionError("本機缺少 Whisper large-v3-turbo 模型或音訊工具。")
        work = source.parent.resolve()
        wav = work / "normalized.wav"
        output = work / "transcript"
        try:
            subprocess.run([str(self.ffmpeg), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                            "-format_whitelist", DEMUXERS, "-i", str(source.resolve()), "-map", "0:a:0", "-vn",
                            "-t", str(MAX_AUDIO_SECONDS + 1), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
                           check=True, capture_output=True, timeout=90)
            with wave.open(str(wav), "rb") as audio:
                frames = audio.getnframes()
            if frames > MAX_AUDIO_SECONDS * 16000:
                raise TranscriptionError("這份錄音超過 30 分鐘，請分成多段傳送。")
            if frames == 0:
                raise TranscriptionError("音檔沒有可轉寫的內容。")
            if self.binary.is_file() and self.checkpoint.is_file():
                command = [str(self.binary), str(wav), "--model", str(self.checkpoint.resolve()), "--language", "zh",
                           "--output_dir", str(work), "--output_format", "txt", "--fp16", "False", "--verbose", "False",
                           "--initial_prompt", PROMPT]
                result = work / "normalized.txt"
                runner = "Whisper large-v3-turbo"
            else:
                command = [str(self.ggml_binary), "-m", str(self.ggml_model.resolve()), "-l", "zh", "--prompt", PROMPT,
                           "-f", str(wav), "-otxt", "-of", str(output), "-np"]
                result = output.with_suffix(".txt")
                runner = "whisper.cpp large-v3-turbo（本機量化版）"
            subprocess.run(command, check=True, capture_output=True, timeout=1800)
            transcript = result.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError, EOFError, wave.Error, subprocess.SubprocessError):
            raise TranscriptionError("本機轉寫失敗。請重傳可播放的語音或音檔。") from None
        if not transcript:
            raise TranscriptionError("本機轉寫沒有辨識出可整理的語句。")
        if len(transcript) > MAX_TRANSCRIPT:
            raise TranscriptionError("本機逐字稿過長，請將錄音分段後重傳。")
        return Transcription(transcript, runner)
