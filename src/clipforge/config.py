"""Settings loaded from environment / .env. No secrets live in code.

Every knob has a default that works on an Apple Silicon Mac; override in `.env`
(see `.env.example`) or with CLIPFORGE_* environment variables.
"""

from __future__ import annotations

import platform
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def is_apple_silicon() -> bool:
    return platform.system() == "Darwin" and platform.machine() == "arm64"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_prefix="CLIPFORGE_",
        extra="ignore",
        populate_by_name=True,
    )

    # --- paths -------------------------------------------------------------
    data_dir: Path = PROJECT_ROOT / "data"
    prompts_dir: Path = PROJECT_ROOT / "prompts"
    fonts_dir: Path = PROJECT_ROOT / "assets" / "fonts"

    # --- ffmpeg ------------------------------------------------------------
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    # auto = h264_videotoolbox on Apple Silicon if it works, else libx264
    video_encoder: Literal["auto", "h264_videotoolbox", "libx264"] = "auto"
    video_bitrate: str = "8M"  # videotoolbox target bitrate
    x264_crf: int = 20
    x264_preset: str = "medium"

    # --- ingest ------------------------------------------------------------
    download_max_height: int = 2160  # vertical crops of 16:9 need resolution; 4K crops to ~1215x2160
    download_retries: int = 10

    # --- transcription -----------------------------------------------------
    transcribe_backend: Literal["auto", "mlx", "faster-whisper"] = "auto"
    whisper_model: str = "large-v3-turbo"
    whisper_language: str | None = None  # None = auto-detect
    # Anything longer than this is transcribed in chunks, each cached separately,
    # so a crash at 1h50m doesn't throw away the first 1h50m.
    transcribe_chunk_threshold_s: float = 7200.0
    transcribe_chunk_s: float = 1800.0
    transcribe_chunk_overlap_s: float = 5.0
    diarize: bool = False
    hf_token: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("CLIPFORGE_HF_TOKEN", "HF_TOKEN")
    )

    # --- signals -----------------------------------------------------------
    scene_detection: bool = True
    scene_threshold: float = 27.0

    # --- LLM (provider-agnostic, OpenAI-compatible chat completions) --------
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("CLIPFORGE_LLM_API_KEY", "OPENROUTER_API_KEY"),
    )
    llm_model: str = "anthropic/claude-sonnet-5.5"
    # OpenAI, wired in directly: set OPENAI_API_KEY (in .env or your shell) and ClipForge talks to
    # api.openai.com with openai_model, whatever the CLIPFORGE_LLM_* settings say.
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("OPENAI_API_KEY", "CLIPFORGE_OPENAI_API_KEY")
    )
    openai_model: str = "gpt-4.1"
    openai_base_url: str = "https://api.openai.com/v1"
    llm_temperature: float = 0.3
    llm_max_tokens: int = 4000
    llm_timeout_s: float = 180.0
    llm_max_retries: int = 4
    llm_concurrency: int = 4
    llm_json_mode: bool = True  # send response_format=json_object (auto-disabled if the provider rejects it)
    # USD per 1M tokens. Only used when the provider doesn't report cost itself.
    llm_price_prompt_per_m: float | None = None
    llm_price_completion_per_m: float | None = None
    # Sent as `reasoning_effort` when set. "none" turns off thinking on local reasoning models,
    # which otherwise spend the whole token budget thinking and return no answer.
    llm_reasoning_effort: str | None = None

    # --- local LLM (scorer "local": free, runs on this Mac through Ollama) ---
    local_llm_base_url: str = "http://localhost:11434/v1"
    local_llm_model: str = "gemma4:26b-mlx"

    # --- highlight detection ----------------------------------------------
    clip_min_s: float = 20.0
    clip_max_s: float = 60.0
    clip_count: int = 10
    window_s: float = 300.0
    window_overlap_s: float = 60.0
    candidates_per_window: int = 4
    llm_weight: float = 0.8  # final = llm_weight * llm + (1 - llm_weight) * signals
    dedupe_overlap: float = 0.5  # drop a candidate if it overlaps a better one by > this fraction
    # Quality floor (0-100). Clips below it are dropped once 3 better ones are kept: you get
    # fewer clips from a weak source instead of padding. 0 turns it off.
    clip_min_score: float = 55.0

    # --- render ------------------------------------------------------------
    caption_preset: str = "bold-pop"
    hook_overlay: bool = True
    hook_overlay_s: float = 3.0
    # Punch-in zooms: alternate between the normal frame and a tighter one at sentence breaks,
    # and punch in on the payoff (the "two-camera" edit that keeps talking heads moving).
    # The niche sets the strength; this switches them off everywhere.
    punch_zooms: bool = True
    # auto = follow the speaker's face when one is found, letterbox landscape video without faces,
    # centre crop otherwise. Also: center | face | letterbox | stacked (clip over looping gameplay).
    render_layout: Literal["auto", "center", "face", "letterbox", "stacked"] = "auto"
    tighten_cuts: bool = True  # cut pauses longer than max_pause_s and filler words
    max_pause_s: float = 0.4
    keep_pause_s: float = 0.12  # breathing room kept around each cut
    remove_fillers: bool = True  # "um", "uh", ... (only if the transcript contains them)
    loudness_normalize: bool = True
    loudness_lufs: float = -14.0  # TikTok/Reels/Shorts play back around -14 LUFS
    # YuNet face detector (OpenCV); `make face-model` downloads it. Missing = no face tracking.
    face_model_path: Path = PROJECT_ROOT / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
    face_sample_fps: float = 5.0

    # --- post text (captions, hashtags, disclosure) -------------------------
    post_platforms: Annotated[list[str], NoDecode] = ["tiktok", "instagram", "youtube"]
    post_metadata: bool = True  # write per-platform post text after render

    # --- service (dashboard) -----------------------------------------------
    database_url: str | None = None  # default: sqlite in data_dir
    redis_url: str | None = None  # set to use Redis + RQ; unset = in-process worker thread
    max_upload_mb: int = 8192

    # --- campaign scout (clipforge scout) -----------------------------------
    # Platforms you post to; campaigns that pay only elsewhere are skipped. Comma-separated in .env.
    scout_platforms: Annotated[list[str], NoDecode] = ["tiktok", "instagram", "youtube"]
    # Languages your accounts post in; campaigns whose brief reads as another language are flagged.
    scout_languages: Annotated[list[str], NoDecode] = ["en"]
    scout_detail_limit: int = 60  # campaign pages read in full per run (each ~1.5 s)
    scout_max_pages: int = 15  # listing pages (100 campaigns each)
    scout_delay_s: float = 1.5  # pause between requests; be a polite guest
    # Your reach relative to the average clipper on a campaign (0.3 = new account, 1 = average).
    scout_view_factor: float = 1.0
    # Once you've logged views on 3+ campaign posts older than 3 days, use the measured factor
    # (Earnings page) instead of scout_view_factor.
    scout_view_factor_auto: bool = True
    scout_user_agent: str = "ClipForgeScout/0.1 (campaign research; about 1 request per 1.5 s)"

    # --- autopilot (one click: best campaigns -> clips in Review) -------------------
    autopilot_videos_per_run: int = 3  # source videos queued per click (each ~1-3 min to process)
    autopilot_clips_per_video: int = 4  # at most; weak moments are still dropped
    autopilot_scout_max_age_h: float = 20.0  # refresh the campaign list first if it's older

    # --- posting coach ------------------------------------------------------------
    # Your audience's time zone for posting times (IANA name, e.g. America/New_York).
    # Blank = this computer's time zone.
    coach_timezone: str = ""
    coach_posts_per_day: int = (
        2  # per platform; Buffer's data: more posts/week -> more views/post, diminishing
    )
    coach_min_gap_h: float = 3.0  # hours between two posts on one platform

    # --- shared vault (docs/VAULT.md) ------------------------------------------------
    # Usually connected on the dashboard's Vault page (saved in data/vault/connection.json).
    # Set both of these to connect from .env instead; they win over the page.
    vault_url: str = ""
    vault_key: SecretStr | None = None
    vault_auto_upload: bool = True  # every finished clip goes to the vault (rejected ones stay here)
    vault_sync_interval_s: float = 20.0

    # --- misc --------------------------------------------------------------
    stage_retries: int = 2  # extra attempts for transient failures (network, provider 5xx)

    @model_validator(mode="after")
    def _use_openai(self) -> Settings:
        """OPENAI_API_KEY wins: route every cloud LLM call to OpenAI with an OpenAI model."""
        if self.openai_api_key is not None and self.openai_api_key.get_secret_value().strip():
            self.llm_api_key = SecretStr(self.openai_api_key.get_secret_value().strip())
            self.llm_base_url = self.openai_base_url
            if "/" in self.llm_model or not self.llm_model.strip():  # an OpenRouter id like anthropic/...
                self.llm_model = self.openai_model
        return self

    @property
    def uses_openai(self) -> bool:
        return "api.openai.com" in self.llm_base_url

    @field_validator("scout_platforms", "scout_languages", "post_platforms", mode="before")
    @classmethod
    def _split_platforms(cls, v: object) -> object:
        if isinstance(v, str):
            return [p.strip().lower() for p in v.split(",") if p.strip()]
        return v

    def llm_settings_for(self, scorer: str) -> Settings:
        """Settings the LLM client should use for a clip-picker choice.

        "local" points the same OpenAI-compatible client at Ollama on this Mac: no key, no cost,
        one request at a time (they share one GPU), thinking off, and a longer timeout.
        """
        if scorer != "local":
            return self
        return self.model_copy(
            update={
                "llm_base_url": self.local_llm_base_url,
                "llm_model": self.local_llm_model,
                "llm_api_key": SecretStr("ollama"),
                "llm_reasoning_effort": "none",
                "llm_concurrency": 1,
                "llm_timeout_s": max(self.llm_timeout_s, 600.0),
                "llm_price_prompt_per_m": 0.0,
                "llm_price_completion_per_m": 0.0,
            }
        )

    def resolved_transcribe_backend(self) -> Literal["mlx", "faster-whisper"]:
        if self.transcribe_backend != "auto":
            return self.transcribe_backend
        return "mlx" if is_apple_silicon() else "faster-whisper"

    def resolved_database_url(self) -> str:
        return self.database_url or f"sqlite:///{self.data_dir / 'clipforge.db'}"

    def llm_key_hint(self) -> str | None:
        """A warning if the LLM key can't belong to the configured provider, else None.

        Catches the common mix-up of pasting another service's key: the provider
        only says "incorrect API key", which doesn't say the key is the wrong kind.
        """
        if self.llm_api_key is None:
            return None
        key = self.llm_api_key.get_secret_value().strip()
        if "api.openai.com" in self.llm_base_url and not key.startswith("sk-"):
            return (
                "OpenAI keys start with 'sk-', and this one doesn't, so it is probably from another "
                "service. Create one at https://platform.openai.com/api-keys and put it in "
                "OPENAI_API_KEY in .env."
            )
        if "openrouter.ai" in self.llm_base_url and not key.startswith("sk-or-"):
            return (
                "OpenRouter keys start with 'sk-or-', and this one doesn't. If it is an OpenAI key, "
                "set CLIPFORGE_LLM_BASE_URL=https://api.openai.com/v1."
            )
        return None

    @property
    def sources_dir(self) -> Path:
        return self.data_dir / "sources"

    @property
    def scout_dir(self) -> Path:
        return self.data_dir / "scout"


@lru_cache
def get_settings() -> Settings:
    return Settings()
