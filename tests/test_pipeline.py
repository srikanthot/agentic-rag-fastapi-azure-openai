from collections import Counter

from manualrag.models import Chunk, ChunkType, Extraction


def test_manifest_records_lineage(manifest):
    docs = {(d["doc_id"], d["revision"]): d for d in manifest["documents"]}
    assert ("CE-DT-100", "C") in docs and ("CE-DT-100", "B") in docs
    scanned = docs[("CE-FS-050", "D")]
    assert scanned["ocr_pages"] == [1]
    assert all(len(d["source_sha256"]) == 64 for d in manifest["documents"])
    assert manifest["chunker_version"]


def test_older_revision_is_superseded(manifest, chunks, all_chunks):
    assert "CE-DT-100 Rev B" in manifest["superseded_revisions"]
    assert all(c.revision != "B" for c in chunks if c.doc_id == "CE-DT-100")
    assert any(c.superseded for c in all_chunks)


def test_every_chunk_type_is_produced(chunks):
    types = Counter(c.chunk_type for c in chunks)
    for t in ChunkType:
        assert types[t] > 0, t


def test_table_rows_repeat_the_header(chunks):
    rows = [c for c in chunks if c.chunk_type == ChunkType.TABLE_ROW and "kVA: 500;" in c.content]
    fuse_row = next(c for c in rows if "Bay-O-Net" in c.content)
    assert "Bay-O-Net sensing fuse: C12 (40 A)" in fuse_row.content
    assert fuse_row.section.startswith("3 Overcurrent")


def test_procedures_stay_whole_with_warning(chunks):
    proc = next(c for c in chunks if c.chunk_type == ChunkType.PROCEDURE and "Bay-O-Net fuse" in c.section)
    assert "WARNING" in proc.content
    for step in range(1, 5):
        assert f"Step {step}." in proc.content
    assert proc.is_safety_critical


def test_ocr_chunks_carry_confidence(chunks):
    ocr = [c for c in chunks if c.extraction == Extraction.OCR]
    assert ocr and all(c.ocr_confidence and c.ocr_confidence > 0 for c in ocr)


def test_footer_text_is_not_in_chunks(chunks):
    assert not any("Page 2" in c.content and "Contoso Energy |" in c.content for c in chunks)


def test_chunk_roundtrip_and_citation(chunks):
    c = chunks[0]
    again = Chunk.from_dict(c.to_dict())
    assert again == c
    assert c.citation().startswith(f"{c.doc_id} Rev {c.revision}, p.")


def test_chunk_ids_are_unique(all_chunks):
    ids = [c.chunk_id for c in all_chunks]
    assert len(ids) == len(set(ids))
