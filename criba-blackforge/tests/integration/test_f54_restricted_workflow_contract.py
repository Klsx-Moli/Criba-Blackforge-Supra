"""F54: workflow completion is not process isolation or scientific proof.

The fixture was produced by the real F53B SUPRA manager and tools, offline.
Mutations below exercise the actual CRIBA HTTP client with MockTransport.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from criba.integrations.supra_client import SupraClient, SupraClientConfig, SupraClientError


@pytest.fixture
def completed():
    return json.loads((Path(__file__).parent / 'fixtures/f54_completed_f53b.json').read_text(encoding='utf-8'))


def _invoke(payload, operation, *, requested='project', dossier=None):
    body = deepcopy(payload)
    if operation != 'post':
        body.update(status_source='PERSISTED_STATE', persisted_artifact_status='VERIFIED_FROM_ARTIFACT')
    if operation == 'artifact':
        body['artifact_read_contract'] = 'supra-artifact-read/1'

    def handle(request):
        if operation == 'post':
            assert request.method == 'POST'
            assert request.url.path == '/api/v1/projects'
            sent = json.loads(request.content)
            assert sent['project_id'] == requested
            if dossier is not None:
                assert sent['criba_dossier'] == dossier
                assert sent['criba_payload_fingerprint'] == body['posture']['criba_dossier_receipt']['payload_fingerprint']
        else:
            assert request.method == 'GET'
            assert request.url.path == '/api/v1/projects/' + requested
            assert request.url.params.get('artifact_only') == ('true' if operation == 'artifact' else None)
        return httpx.Response(201 if operation == 'post' else 200, json=body)

    with SupraClient(SupraClientConfig(endpoint='http://supra.test'), transport=httpx.MockTransport(handle)) as client:
        if operation == 'post':
            return client.run_project(objective='fixture objective', project_id=requested, criba_dossier=dossier)
        if operation == 'artifact':
            return client.get_project_from_artifact(requested)
        return client.get_project(requested)


@pytest.mark.parametrize('operation', ['post', 'get', 'artifact'])
def test_restricted_completed_is_readable_without_inventing_isolation(completed, operation):
    result = _invoke(completed, operation)
    assert result.completion_status == 'COMPLETED'
    assert result.verification_status == 'PASS'
    assert result.scientific_status == 'NOT_VALIDATED'
    assert result.secure_sandbox_status == 'RESTRICTED_BOUND_PASS_NOT_ISOLATED'
    posture = result.posture if operation == 'post' else result.posture.model_dump()
    execution = posture['restricted_execution_results'][-1]
    assert execution['process_isolated'] is False
    assert execution['secure_for_untrusted_code'] is False
    assert execution['scientific_validation'] is False


@pytest.mark.parametrize('operation', ['post', 'get', 'artifact'])
@pytest.mark.parametrize('version', ['f52', 'f53b'])
@pytest.mark.parametrize('mutation', [
    'unknown-verdict', 'conditional', 'wrong-scope', 'wrong-verification-scope',
    'scientific-promotion', 'nested-scientific-promotion', 'wrong-project', 'wrong-stage',
    'missing-report', 'report-fail', 'report-other-candidate', 'report-other-scope',
    'missing-selected', 'candidate-duplicate', 'selected-content', 'candidate-mechanism',
    'missing-attempt', 'bad-attempt', 'zero-generation', 'bool-generation', 'string-generation',
    'missing-current', 'stale-attempt', 'stale-generation', 'duplicate-current', 'duplicate-execution-id',
    'observed-fail', 'passed-false', 'passed-integer', 'unbound', 'wrong-semantics',
    'bool-semantics', 'float-semantics', 'wrong-candidate', 'wrong-mechanism', 'wrong-claim', 'invalid-protocol',
    'process-isolation', 'untrusted-safety', 'side-effects', 'execution-science',
    'execution-scope', 'execution-classification', 'missing-execution-id', 'execution-error',
    'contradictory-output', 'output-unbound', 'output-fail', 'workflow-error',
    'isolation-label-switch', 'unreported-sandbox', 'request-id-mismatch',
])
def test_restricted_completion_rejects_contradictory_telemetry(completed, operation, mutation, version):
    if version == 'f52':
        completed = json.loads((Path(__file__).parent / 'fixtures/f54_completed_f52.json').read_text(encoding='utf-8'))
    p = completed['posture']; e = p['restricted_execution_results'][0]; r = p['verification']; out = p['final_output']
    requested = 'project'
    if mutation == 'unknown-verdict': completed['verification_status'] = 'UNKNOWN'
    elif mutation == 'conditional': completed['verification_status'] = 'CONDITIONAL_PASS'
    elif mutation == 'wrong-scope': completed['status_scope'] = 'SCIENTIFIC_VALIDATION'
    elif mutation == 'wrong-verification-scope': completed['verification_scope'] = 'CAUSAL_PROOF'
    elif mutation == 'scientific-promotion': completed['scientific_status'] = 'VALIDATED'
    elif mutation == 'nested-scientific-promotion': out['scientific_status'] = 'VALIDATED'
    elif mutation == 'wrong-project': p['project_id'] = 'other'
    elif mutation == 'wrong-stage': p['stage'] = 'BLOCKED';p['final_output']=None
    elif mutation == 'missing-report': p['verification'] = None
    elif mutation == 'report-fail': r['verdict'] = 'FAIL'
    elif mutation == 'report-other-candidate': r['candidate_id'] = 'other'
    elif mutation == 'report-other-scope': r['verification_scope'] = 'CAUSAL_PROOF'
    elif mutation == 'missing-selected': p['selected_candidate'] = None
    elif mutation == 'candidate-duplicate': p['candidates'].append(deepcopy(p['candidates'][0]))
    elif mutation == 'selected-content': p['selected_candidate']['hypothesis'] = 'another claim'
    elif mutation == 'candidate-mechanism':
        p['selected_candidate']['hypothesis'] = p['candidates'][0]['hypothesis'] = 'another claim'
    elif mutation == 'missing-attempt': p['restricted_execution_attempt_id'] = None
    elif mutation == 'bad-attempt': p['restricted_execution_attempt_id'] = e['attempt_id'] = 'invalid'
    elif mutation == 'zero-generation': p['restricted_execution_generation'] = e['attempt_generation'] = 0
    elif mutation == 'bool-generation': p['restricted_execution_generation'] = e['attempt_generation'] = True
    elif mutation == 'string-generation': p['restricted_execution_generation'] = e['attempt_generation'] = '1'
    elif mutation == 'missing-current': p['restricted_execution_results'] = []
    elif mutation == 'stale-attempt': p['restricted_execution_attempt_id'] = 'attempt-' + 'f'*32
    elif mutation == 'stale-generation': p['restricted_execution_generation'] += 1
    elif mutation == 'duplicate-current':
        duplicate=deepcopy(e);duplicate['execution_id']='exec-duplicate';p['restricted_execution_results'].append(duplicate)
    elif mutation == 'duplicate-execution-id':
        stale=deepcopy(e);stale['attempt_id']='attempt-'+'f'*32;p['restricted_execution_results'].append(stale)
    elif mutation == 'observed-fail': e['observed_result'] = 'FAIL'
    elif mutation == 'passed-false': e['passed'] = False
    elif mutation == 'passed-integer': e['passed'] = 1
    elif mutation == 'unbound': e['identity_bound'] = False
    elif mutation == 'wrong-semantics': e['execution_semantics_version'] = 3
    elif mutation == 'bool-semantics': e['execution_semantics_version'] = True
    elif mutation == 'float-semantics': e['execution_semantics_version'] = 2.0
    elif mutation == 'wrong-candidate': e['candidate_id'] = 'other'
    elif mutation == 'wrong-mechanism': e['mechanism_version'] = 'sha256:'+'f'*64
    elif mutation == 'wrong-claim': e['claim_id'] = 'claim-'+'f'*24
    elif mutation == 'invalid-protocol': e['protocol_version'] = 'sha256:invalid'
    elif mutation == 'process-isolation': e['process_isolated'] = True
    elif mutation == 'untrusted-safety': e['secure_for_untrusted_code'] = True
    elif mutation == 'side-effects': e['side_effects_contained'] = True
    elif mutation == 'execution-science': e['scientific_validation'] = True
    elif mutation == 'execution-scope': e['result_scope'] = 'SCIENTIFIC_VALIDATION'
    elif mutation == 'execution-classification': e['execution_classification'] = 'ISOLATED'
    elif mutation == 'missing-execution-id': e['execution_id'] = ''
    elif mutation == 'execution-error': e['error_type'] = 'RuntimeError'
    elif mutation == 'contradictory-output': out['workflow_status'] = 'BLOCKED'
    elif mutation == 'output-unbound': out['restricted_execution_identity_bound'] = False
    elif mutation == 'output-fail': out['restricted_execution_status'] = 'BOUND_FAIL'
    elif mutation == 'workflow-error': p['error_message'] = 'failure'
    elif mutation == 'isolation-label-switch': completed['secure_sandbox_status'] = 'ISOLATED_BOUND_PASS'
    elif mutation == 'unreported-sandbox': completed['secure_sandbox_status'] = 'NOT_REPORTED'
    elif mutation == 'request-id-mismatch': requested = 'other'
    else: raise AssertionError(mutation)
    with pytest.raises(SupraClientError):
        _invoke(completed, operation, requested=requested)


@pytest.mark.parametrize('operation', ['post', 'get', 'artifact'])
def test_historical_failed_arrival_does_not_override_current_attempt(completed, operation):
    p = completed['posture']
    stale = deepcopy(p['restricted_execution_results'][0])
    stale.update(attempt_id='attempt-'+'f'*32, execution_id='exec-stale', passed=False, observed_result='FAIL', identity_bound=False)
    p['restricted_execution_results'].append(stale)
    assert _invoke(completed, operation).completion_status == 'COMPLETED'


@pytest.mark.parametrize('operation', ['post', 'get', 'artifact'])
def test_f52_wire_contract_still_readable(operation):
    payload = json.loads((Path(__file__).parent / 'fixtures/f54_completed_f52.json').read_text(encoding='utf-8'))
    assert _invoke(payload, operation).secure_sandbox_status == 'RESTRICTED_BOUND_PASS_NOT_ISOLATED'


@pytest.mark.parametrize('operation', ['post', 'get', 'artifact'])
@pytest.mark.parametrize('mutation', [
    'no-status-scope', 'no-science', 'no-verification-scope', 'missing-execution-flag',
    'missing-report-binding', 'missing-generation', 'wrong-binding-generation',
    'mismatched-provenance-binding', 'wrong-report-digest', 'wrong-context-digest',
    'changed-report-text', 'changed-invariants', 'changed-revision', 'missing-v3-fields',
    'wrong-transformation', 'v2-with-v3-binding', 'wrong-provenance-scope',
    'wrong-provenance-report', 'wrong-provenance-execution', 'wrong-output-project',
    'output-verdict', 'promoted-receipt', 'claimed-mechanism-execution',
    'oversized-generation', 'bool-execution-generation', 'conflicting-attempt-generation',
])
def test_versioned_projection_is_not_just_a_status_label(completed, operation, mutation):
    p = completed['posture']; r = p['verification']; b = r['verification_binding']; out=p['final_output']; prov=out['evidence_provenance']; e=p['restricted_execution_results'][0]
    if mutation == 'no-status-scope': completed.pop('status_scope')
    elif mutation == 'no-science': completed.pop('scientific_status')
    elif mutation == 'no-verification-scope': completed.pop('verification_scope')
    elif mutation == 'missing-execution-flag': e.pop('process_isolated')
    elif mutation == 'missing-report-binding': r.pop('verification_binding')
    elif mutation == 'missing-generation': p.pop('verification_generation')
    elif mutation == 'wrong-binding-generation': b['generation'] += 1; prov['verification_binding']=deepcopy(b)
    elif mutation == 'mismatched-provenance-binding': prov['verification_binding']['generation'] += 1
    elif mutation == 'wrong-report-digest': b['report_sha256']='sha256:'+'a'*64; prov['verification_binding']=deepcopy(b)
    elif mutation == 'wrong-context-digest': b['context_sha256']='sha256:'+'a'*64; prov['verification_binding']=deepcopy(b)
    elif mutation == 'changed-report-text': r['rationale']='different report'
    elif mutation == 'changed-invariants': p['decomposition']['invariants']=['integrity']
    elif mutation == 'changed-revision': p['candidate_revision']='revision-'+'a'*32
    elif mutation == 'missing-v3-fields': r.pop('verification_binding'); p.pop('verification_generation'); prov.pop('verification_binding')
    elif mutation == 'wrong-transformation': prov['transformation']='record_checkpoint_payload_v4'
    elif mutation == 'v2-with-v3-binding': prov['transformation']='record_checkpoint_payload_v2'
    elif mutation == 'wrong-provenance-scope': prov['scope']='SCIENTIFIC_VALIDATION'
    elif mutation == 'wrong-provenance-report': prov['verification_report_id']='rep-old'
    elif mutation == 'wrong-provenance-execution': prov['restricted_execution_ids']=['exec-old']
    elif mutation == 'wrong-output-project': out['project_id']='other'
    elif mutation == 'output-verdict': out['verification_verdict']='FAIL'
    elif mutation == 'promoted-receipt': completed['criba_planning_receipt_status']='PRESERVED_NOT_EXECUTED'
    elif mutation == 'claimed-mechanism-execution': completed['criba_mechanism_execution_status']='EXECUTED'
    elif mutation == 'oversized-generation': p['restricted_execution_generation']=e['attempt_generation']=1<<53
    elif mutation == 'bool-execution-generation': e['attempt_generation']=True
    elif mutation == 'conflicting-attempt-generation': other=deepcopy(e);other['execution_id']='exec-other-generation';other['attempt_generation']+=1;p['restricted_execution_results'].append(other)
    else: raise AssertionError(mutation)
    with pytest.raises(SupraClientError):
        _invoke(completed,operation)


@pytest.mark.parametrize('version', ['f52','f53b'])
@pytest.mark.parametrize('operation', ['post', 'get', 'artifact'])
def test_completed_preserves_real_planning_receipt_without_execution_claim(version, operation):
    fixtures=Path(__file__).parent/'fixtures'
    payload=json.loads((fixtures/f'f54_completed_{version}_receipt.json').read_text(encoding='utf-8'))
    dossier=json.loads((fixtures/'f54_dossier.json').read_text(encoding='utf-8'))
    result=_invoke(payload, operation, dossier=dossier)
    assert result.completion_status=='COMPLETED'
    assert result.criba_mechanism_execution_status=='NOT_EXECUTED'
    assert result.criba_planning_receipt_status=='PRESERVED_NOT_EXECUTED'
    assert result.scientific_status=='NOT_VALIDATED'
    posture=result.posture if operation=='post' else result.posture.model_dump()
    assert posture['criba_dossier_receipt']['execution_status']=='NOT_EXECUTED'
    assert posture['criba_dossier_receipt']['scientific_status']=='NOT_VALIDATED'


@pytest.mark.parametrize('operation', ['post','get','artifact'])
@pytest.mark.parametrize('mutation', ['receipt-scope','receipt-execution','receipt-scientific','summary-planning','summary-mechanism'])
def test_legacy_v2_planning_receipt_cannot_be_promoted(operation,mutation):
    payload=json.loads((Path(__file__).parent/'fixtures/f54_completed_f52_receipt.json').read_text(encoding='utf-8'))
    receipt=payload['posture']['criba_dossier_receipt']
    if mutation=='receipt-scope':receipt['receipt_scope']='EXECUTION_PROOF'
    elif mutation=='receipt-execution':receipt['execution_status']='EXECUTED'
    elif mutation=='receipt-scientific':receipt['scientific_status']='VALIDATED'
    elif mutation=='summary-planning':payload['criba_planning_receipt_status']='EXECUTED'
    elif mutation=='summary-mechanism':payload['criba_mechanism_execution_status']='EXECUTED'
    with pytest.raises(SupraClientError):_invoke(payload,operation)
