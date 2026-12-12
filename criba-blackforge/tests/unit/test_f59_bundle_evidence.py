"""Receipt integrity, not a test of physical desktop or Windows binaries."""
import hashlib
import json
import struct
import zlib

import pytest
from scripts import verify_shadow_bundle_journey as gate

PROJECT = 'astram2a1b2c3d4e5'
DIGEST = '1' * 64


def png_bytes():
    # Genuine RGB PNG using only the standard library. Vary pixels enough
    # to pass the historical size criterion without depending on image libs.
    width, height = 900, 600
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data))
    row = bytes(i % 256 for i in range(width * 3))
    raw = b''.join(b'\0' + bytes((value + y) % 256 for value in row) for y in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b''))


@pytest.fixture(scope='module')
def png():
    return png_bytes()


def _fixture(root, png, *, artifact_sha=DIGEST):
    common = dict(project_id=PROJECT, actual_exit_code=0, http_get_status=200,
                  artifact_exists=True, receipt_execution_status='NOT_EXECUTED',
                  receipt_scientific_status='NOT_VALIDATED', status_in_viewport=True,
                  side_status_in_viewport=True, ui_status_visible=True, supra_tab_visible=True,
                  artifact_read_contract='supra-artifact-read/1', provenance_source='PERSISTED_STATE',
                  artifact_sha256=artifact_sha)
    a = dict(common, mode='journey', status='BUNDLED_JOURNEY_PASS')
    b = dict(common, mode='restore', status='BUNDLED_RESTORE_PASS')
    for phase, data, kinds in [('journey', a, ('initial', 'generated', 'supra')),
                               ('restore', b, ('initial', 'restored'))]:
        for kind in kinds:
            (root / f'shadow-{phase}-{kind}.png').write_bytes(png)
            data[f'image_{kind}'] = dict(bytes=len(png), sha256=hashlib.sha256(png).hexdigest(),
                                        width=900, height=600, sampled_distinct_colors=31)
    return a, b


def test_receipts_require_real_files(tmp_path, png):
    a, b = _fixture(tmp_path, png)
    assert gate.summarize(a, b)['status'] == 'BUNDLED_E2E_FAIL'
    result = gate.summarize(a, b, artifact_dir=tmp_path, artifact_sha256=DIGEST)
    assert result['status'] == 'BUNDLED_E2E_PASS'
    assert result['desktop_human_visual_review'] == 'NOT_VERIFIED'
    assert result['external_llm_baseline'] == 'NOT_EXECUTED'
    assert result['scientific_advantage'] == 'NOT_ESTABLISHED'


@pytest.mark.parametrize('bad', ['center', 'side', 'chip', 'tab', 'mode', 'contract', 'provenance',
                                 'digest_mismatch', 'no_digest', 'id', 'exit_bool', 'file_missing',
                                 'hash_wrong', 'bytes_wrong', 'dimension_wrong', 'png_changed', 'png_nonimage',
                                 'phase1_status', 'phase2_status', 'http', 'artifact', 'execution', 'science',
                                 'image_missing', 'image_blank', 'exit_first', 'exit_second'])
def test_cannot_promote_incomplete_or_discordant_evidence(tmp_path, png, bad):
    a, b = _fixture(tmp_path, png)
    digest = DIGEST
    flag = {'center':'status_in_viewport', 'side':'side_status_in_viewport', 'chip':'ui_status_visible',
            'tab':'supra_tab_visible'}
    if bad in flag: b[flag[bad]] = False
    elif bad == 'mode': b['mode'] = 'journey'
    elif bad == 'contract': a.pop('artifact_read_contract')
    elif bad == 'provenance': b['provenance_source'] = 'IN_PROCESS_MEMORY_CACHE'
    elif bad == 'digest_mismatch': b['artifact_sha256'] = '2'*64
    elif bad == 'no_digest': digest = None
    elif bad == 'id': a['project_id'] = b['project_id'] = 'foreign'
    elif bad == 'exit_bool': b['actual_exit_code'] = False
    elif bad == 'file_missing': (tmp_path/'shadow-restore-restored.png').unlink()
    elif bad == 'hash_wrong': b['image_restored']['sha256'] = 'a'*64
    elif bad == 'bytes_wrong': b['image_restored']['bytes'] += 1
    elif bad == 'dimension_wrong': b['image_restored']['width'] += 1
    elif bad == 'png_changed': (tmp_path/'shadow-restore-restored.png').write_bytes(png[:-1]+b'x')
    elif bad == 'png_nonimage':
        data = b'x'*len(png)
        (tmp_path/'shadow-restore-restored.png').write_bytes(data)
        b['image_restored']['sha256'] = hashlib.sha256(data).hexdigest()
    elif bad == 'phase1_status': a['status'] = 'STARTUP_SMOKE_PASS'
    elif bad == 'phase2_status': b['status'] = 'NOT_EXECUTED'
    elif bad == 'http': a['http_get_status'] = 500
    elif bad == 'artifact': b['artifact_exists'] = False
    elif bad == 'execution': a['receipt_execution_status'] = 'EXECUTED'
    elif bad == 'science': b['receipt_scientific_status'] = 'VALIDATED'
    elif bad == 'image_missing': b.pop('image_restored')
    elif bad == 'image_blank': a['image_generated']['sampled_distinct_colors'] = 1
    elif bad == 'exit_first': a['actual_exit_code'] = 3
    elif bad == 'exit_second': b['actual_exit_code'] = 2
    assert gate.summarize(a, b, artifact_dir=tmp_path, artifact_sha256=digest)['status'] == 'BUNDLED_E2E_FAIL'


def _artifact(home, *, project_id=PROJECT):
    folder = home/'supra_state'
    folder.mkdir(parents=True, exist_ok=True)
    p = folder/f'{PROJECT}.json'
    p.write_text(json.dumps({'project_id':project_id, 'criba_dossier_receipt':
                            {'execution_status':'NOT_EXECUTED', 'scientific_status':'NOT_VALIDATED'}}))
    return p


def test_artifact_digest_exact_identity_and_scope(tmp_path):
    path = _artifact(tmp_path)
    assert gate._artifact_digest(tmp_path, PROJECT) == hashlib.sha256(path.read_bytes()).hexdigest()
    path = _artifact(tmp_path, project_id='different')
    with pytest.raises(RuntimeError, match='identity mismatch'):
        gate._artifact_digest(tmp_path, PROJECT)


def _source_fixture(home, png, fault):
    """Simulate only the frozen process. Verify its real SQLite output outside it."""
    from contextlib import closing

    from criba.intelligence.refresh import refresh_sources
    from criba.intelligence.storage.store import IntelligenceStore

    with closing(IntelligenceStore(home / "intelligence.sqlite3")) as store:
        report = refresh_sources([gate._SOURCE_FIXTURE_QUERY], offline=True, store=store)
        assert report["state"] == "partial" and report["totals"]["http_requests"] == 0
        if fault in {"source_doc_missing", "source_report_missing"}:
            with store._conn:
                if fault == "source_doc_missing":
                    store._conn.execute("DELETE FROM intel_documents WHERE source_id='crossref'")
                else:
                    store._conn.execute("DELETE FROM intel_cache WHERE cache_key LIKE 'refresh:%'")

    folder = home / "bundle-verification"
    folder.mkdir()
    (folder / "shadow-sources-cache-only.png").write_bytes(png)
    return {
        "mode": "sources", "status": "BUNDLED_SOURCES_PASS", "actual_exit_code": 0,
        "visible_partial": True, "transport": "CACHE_ONLY_WITH_EGRESS_TRIPWIRE",
        "transport_attempts": int(fault == "source_egress"),
        "run_id": report["run_id"],
        "image_cache-only": {
            "bytes": len(png), "sha256": hashlib.sha256(png).hexdigest(),
            "width": 900, "height": 600, "sampled_distinct_colors": 31,
        },
    }


@pytest.mark.parametrize(
    'fault',
    [
        'copy', 'artifact_changed', 'exe_changed', 'exe_changed_after_journey', 'bad_receipt',
        'source_doc_missing', 'source_report_missing', 'source_egress',
        'exe_changed_after_sources', 'none',
    ],
)
def test_main_integration_failure_cannot_leave_pass(monkeypatch, tmp_path, png, fault):
    exe = tmp_path/'CribaShadow.exe'
    exe.write_bytes(b'synthetic executable fixture, never executed')
    output = tmp_path/'evidence'
    # Only the OS gate is bypassed for orchestration tests. The real wrapper
    # code checks files, hashes, copying, exit and result. No EXE is executed.
    class LocalOS:
        name = 'nt'
        def __getattr__(self, name): return getattr(__import__('os'), name)
    monkeypatch.setattr(gate, 'os', LocalOS())
    monkeypatch.delenv("CRIBA_IIE_EXTRA_SOURCES", raising=False)
    from criba.intelligence.sources.transport import Transport

    def unexpected_network(*args, **kwargs):
        pytest.fail("The orchestration fixture may not use live sources")

    monkeypatch.setattr(Transport, "_real_sender", unexpected_network)
    state = {"phases": []}
    def launch(exe_path, home, mode, **kwargs):
        state["phases"].append(mode)
        if mode == "sources":
            evidence = _source_fixture(home, png, fault)
            if fault == "exe_changed_after_sources":
                exe_path.write_bytes(b"synthetic changed fixture bytes")
            return evidence
        if mode == 'journey':
            path = _artifact(home)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            folder = home/'bundle-verification'
            folder.mkdir()
            state['reports'] = _fixture(folder, png, artifact_sha=digest)
            if fault == "exe_changed_after_journey":
                exe_path.write_bytes(b"synthetic changed fixture bytes")
            return state['reports'][0]
        if fault == 'artifact_changed':
            path = home/'supra_state'/f'{PROJECT}.json'
            path.write_bytes(path.read_bytes()+b'\n')
        if fault == 'exe_changed': exe_path.write_bytes(b'changed')
        if fault == 'bad_receipt': return dict(state['reports'][1], status_in_viewport=False)
        return state['reports'][1]
    monkeypatch.setattr(gate, '_launch', launch)
    if fault == 'copy':
        def fail(*args): raise OSError('synthetic copy failure')
        monkeypatch.setattr(gate.shutil, 'copy2', fail)
    code = gate.main([str(exe), '--artifacts', str(output)])
    result = json.loads((output/'bundle-e2e-result.json').read_text())
    assert (code == 0) is (fault == 'none')
    assert (result['status'] == 'BUNDLED_E2E_PASS') is (fault == 'none')
    assert result['bundle_real_qt_callbacks'] is (fault == 'none')
    expected_phases = ["journey"]
    if fault != "exe_changed_after_journey":
        expected_phases.append("restore")
    if fault in {
        "source_doc_missing", "source_report_missing", "source_egress",
        "exe_changed_after_sources", "none",
    }:
        expected_phases.append("sources")
    assert state["phases"] == expected_phases
    if fault == "none":
        assert result["sources"]["status"] == "BUNDLED_SOURCES_PASS"
        assert result["sources"]["durable_evidence_verified"] is True
        assert result["sources"]["source_network_requests"] == 0
