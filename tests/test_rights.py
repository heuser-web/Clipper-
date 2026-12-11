import pytest

from clipforge.errors import RightsGateError
from clipforge.models import Rights, RightsBasis, SourceRecord
from clipforge.pipeline.ingest import ingest_file, ingest_url
from clipforge.rights import parse_rights, require_rights


@pytest.mark.parametrize("basis", ["owned", "licensed", "creator_campaign", "permission_granted", " OWNED "])
def test_valid_bases(basis):
    r = parse_rights(basis, "https://example.com/proof")
    assert isinstance(r.basis, RightsBasis)


@pytest.mark.parametrize("basis", [None, "", "   ", "fair_use", "stolen"])
def test_missing_or_unknown_basis_is_refused(basis):
    with pytest.raises(RightsGateError):
        parse_rights(basis)


def test_require_rights_on_records():
    rec = SourceRecord(id="x", kind="url", input="u", rights=Rights(basis=RightsBasis.LICENSED))
    assert require_rights(rec).basis is RightsBasis.LICENSED
    assert require_rights({"rights": {"basis": "owned"}}).basis is RightsBasis.OWNED
    with pytest.raises(RightsGateError):
        require_rights(None)
    with pytest.raises(RightsGateError):
        require_rights({"rights": None})
    with pytest.raises(RightsGateError):
        require_rights({"rights": {"basis": "nope"}})


def test_ingest_refuses_before_touching_network_or_disk(settings, tmp_path):
    with pytest.raises(RightsGateError):
        ingest_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ", None, settings)  # type: ignore[arg-type]
    f = tmp_path / "v.mp4"
    f.write_bytes(b"not a video")
    with pytest.raises(RightsGateError):
        ingest_file(f, None, settings)  # type: ignore[arg-type]
    assert not settings.sources_dir.exists()


def test_stages_refuse_a_source_whose_rights_were_removed(settings, make_source):
    from clipforge.pipeline.transcribe import transcribe_source

    ws = make_source()
    raw = ws.source_json.read_text().replace('"basis": "owned"', '"basis": "pirated"')
    ws.source_json.write_text(raw)
    with pytest.raises(RightsGateError):
        transcribe_source(ws, settings)
    ws.source_json.write_text(raw.replace('"rights": {', '"rights_removed": {'))
    with pytest.raises(RightsGateError):
        transcribe_source(ws, settings)


@pytest.mark.parametrize(
    ("msg", "permanent"),
    [
        ("ERROR: [youtube] xxxxxxxxxxx: This video is unavailable", True),
        ("ERROR: [youtube] abc: Private video. Sign in if you've been granted access", True),
        ("ERROR: [youtube] abc: Sign in to confirm you're not a bot", True),
        ("ERROR: Unsupported URL: https://example.com/", True),
        ("ERROR: unable to download video data: HTTP Error 503: Service Unavailable", False),
        ("ERROR: [download] Got error: The read operation timed out", False),
    ],
)
def test_download_errors_are_classified(msg, permanent):
    from clipforge.errors import IngestError, TransientError
    from clipforge.pipeline.ingest import _ydl_error

    err = _ydl_error(Exception(msg))
    assert isinstance(err, IngestError if permanent else TransientError)
