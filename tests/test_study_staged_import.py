"""Regression tests for controlled Study import staging, persistence, and sandbox boundaries."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.websocket.handlers.study import StudyWebSocketHandler
from services.study_service import StudyService


def _minimal_pdf_bytes(text: str = "IT Consumerization Research Paper") -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
        ),
        f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
        + stream
        + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def test_staged_pdf_import_copies_to_internal_storage_cleans_staging_and_persists(tmp_path):
    ws = tmp_path / "ws"
    vault = ws / "obsidian_vault"
    ws.mkdir(parents=True, exist_ok=True)
    vault.mkdir(parents=True, exist_ok=True)

    svc = StudyService(workspace_root=str(ws), vault_root=str(vault))
    staged_dir = svc.storage_dir / "imports"
    staged_dir.mkdir(parents=True, exist_ok=True)
    staged_pdf = staged_dir / "abc12345_IT Consumerization.pdf"
    staged_pdf.write_bytes(_minimal_pdf_bytes("IT Consumerization in Enterprise"))

    conn = MagicMock()
    conn.send = AsyncMock()
    conn.broadcast = AsyncMock()
    handler = StudyWebSocketHandler(connections=conn, study_service=svc)

    asyncio.run(
        handler.upload_document(
            MagicMock(),
            {
                "type": "study_upload_document",
                "filename": "IT Consumerization.pdf",
                "title": "IT Consumerization",
                "subject": "Investigação",
                "source_type": "PDF",
                "file_path": str(staged_pdf),
            },
            MagicMock(),
        )
    )

    ready_calls = [
        call.args[0]
        for call in conn.broadcast.await_args_list
        if call.args and isinstance(call.args[0], dict) and call.args[0].get("type") == "study_document_ready"
    ]
    assert len(ready_calls) == 1
    doc_payload = ready_calls[0]["document"]
    doc_id = doc_payload["document_id"]
    stored_fp = Path(doc_payload["metadata"]["file_path"]).resolve()

    # Temporary staging file must have been cleaned up and metadata must reference permanent internal copy
    assert not staged_pdf.exists()
    assert stored_fp.is_file()
    assert "imports" not in stored_fp.parts
    assert stored_fp == (svc.storage_dir / "documents" / doc_id / "original.pdf").resolve()

    # Restart simulation: brand-new StudyService reads persisted document and serves file cleanly
    restarted_svc = StudyService(workspace_root=str(ws), vault_root=str(vault))
    reloaded = restarted_svc.get_document(doc_id)
    assert reloaded is not None
    assert reloaded.title == "IT Consumerization"
    assert Path(reloaded.metadata["file_path"]).is_file()

    # Study modes/quiz/file access remain operational on imported document
    quiz = restarted_svc.generate_quiz(doc_id, question_count=3)
    assert len(quiz.questions) > 0


def test_direct_external_file_path_still_triggers_security_violation(tmp_path):
    ws = tmp_path / "ws"
    ext = tmp_path / "external_desktop" / "mestrado 2 ano" / "Investigação" / "2 artigo"
    vault = ws / "obsidian_vault"
    ws.mkdir(parents=True, exist_ok=True)
    ext.mkdir(parents=True, exist_ok=True)
    vault.mkdir(parents=True, exist_ok=True)

    external_pdf = ext / "IT Consumerization.pdf"
    external_pdf.write_bytes(_minimal_pdf_bytes())

    svc = StudyService(workspace_root=str(ws), vault_root=str(vault))
    conn = MagicMock()
    conn.send = AsyncMock()
    conn.broadcast = AsyncMock()
    handler = StudyWebSocketHandler(connections=conn, study_service=svc)

    asyncio.run(
        handler.upload_document(
            MagicMock(),
            {
                "type": "study_upload_document",
                "filename": "IT Consumerization.pdf",
                "file_path": str(external_pdf),
            },
            MagicMock(),
        )
    )

    fail_calls = [
        call.args[0]
        for call in conn.broadcast.await_args_list
        if call.args and isinstance(call.args[0], dict) and call.args[0].get("type") == "study_document_failed"
    ]
    assert len(fail_calls) == 1
    assert "SECURITY_VIOLATION" in fail_calls[0]["error"]
    assert svc.list_documents() == []
