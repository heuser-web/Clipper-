from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from pydantic import SecretStr

from clipforge.config import PROJECT_ROOT, Settings
from clipforge.models import Rights, RightsBasis, SourceRecord
from clipforge.workspace import SourceWorkspace

FIXTURES = Path(__file__).parent / "fixtures"
CC_FIXTURE = FIXTURES / "kende_interview_90s.mp4"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # _env_file=None: tests never read the developer's .env
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        prompts_dir=PROJECT_ROOT / "prompts",
        fonts_dir=PROJECT_ROOT / "assets" / "fonts",
        llm_api_key=SecretStr("test-key"),
        llm_model="test/model",
        llm_base_url="https://openrouter.ai/api/v1",
        scene_detection=False,
        stage_retries=1,
        local_llm_base_url="http://127.0.0.1:9/v1",  # nothing listens: tests never reach a real Ollama
        coach_timezone="America/New_York",
    )


@pytest.fixture
def make_source(settings: Settings):
    def _make(
        source_id: str = "test-src", duration: float = 300.0, media: Path | None = None
    ) -> SourceWorkspace:
        ws = SourceWorkspace(settings.sources_dir, source_id).ensure()
        media_file = None
        if media is not None:
            dest = ws.media_dir / f"source{media.suffix}"
            shutil.copy2(media, dest)
            media_file = str(dest.relative_to(ws.dir))
        ws.save_source(
            SourceRecord(
                id=source_id,
                kind="file",
                input="test",
                original_url="https://example.com/watch?v=abc",
                title="Building a company",
                creator_name="Test Creator",
                duration_s=duration,
                media_file=media_file,
                rights=Rights(basis=RightsBasis.OWNED),
            )
        )
        return ws

    return _make


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


requires_ffmpeg = pytest.mark.skipif(
    not has_ffmpeg(), reason="ffmpeg/ffprobe not installed (brew install ffmpeg)"
)
