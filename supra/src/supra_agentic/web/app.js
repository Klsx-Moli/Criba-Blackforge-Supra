/**
 * SUPRA Agentic Taskmaster - Frontend Orchestrator v2.5
 */

let currentProjectId = null;
let currentProjectExportable = false;
let viewEpoch = 0;
let listEpoch = 0;
let postPending = false;
let exportEpoch = null;
const unconfirmedIntents = new Set();

const UNEXPORTABLE_ARTIFACTS = new Set(['MISSING', 'UNVERIFIABLE', 'DIVERGES_FROM_CACHE']);

const PROJECT_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const PROJECT_STAGES = new Set([
    'RECEIVED', 'STRUCTURED', 'STRATIFIED', 'RESTRICTED_EXECUTION_VERIFIED',
    'COMPLETED', 'BLOCKED', 'FAILED'
]);

function isRecord(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function validProjectId(id) {
    return typeof id === 'string' && PROJECT_ID.test(id);
}

function rows(value) {
    return Array.isArray(value) ? value.filter(isRecord) : [];
}

function percentage(value, digits = 0) {
    return typeof value === 'number' && Number.isFinite(value)
        ? (value * 100).toFixed(digits) + '%' : 'NOT_AVAILABLE';
}

class RequestError extends Error {
    constructor(status, detail) {
        super('HTTP ' + status + (detail ? ' · ' + detail : ''));
        this.status = status;
    }
}

async function requireOk(response) {
    if (response.ok) return;
    let detail = '';
    if (response.headers.get('content-type')?.includes('application/json')) {
        const payload = await response.json().catch(() => null);
        if (typeof payload?.detail === 'string') detail = payload.detail.trim().slice(0, 240);
    }
    throw new RequestError(response.status, detail);
}

async function readJson(response) {
    await requireOk(response);
    if (!response.headers.get('content-type')?.includes('application/json')) {
        throw new Error('Expected a JSON response.');
    }
    const data = await response.json();
    if (!isRecord(data)) throw new Error('Invalid response.');
    return data;
}

function readProject(data, expectedId = null) {
    const posture = data.posture;
    if (!validProjectId(data.project_id) || (expectedId !== null && data.project_id !== expectedId)
            || !isRecord(posture) || posture.project_id !== data.project_id
            || typeof posture.objective !== 'string' || !PROJECT_STAGES.has(posture.stage)
            || (data.stage !== undefined && data.stage !== posture.stage)) {
        throw new Error('Project response could not be matched to the requested view.');
    }
    return posture;
}

function setNotice(text, error = false) {
    let notice = document.getElementById('supra-operation-notice');
    if (!notice) {
        notice = document.createElement('p');
        notice.id = 'supra-operation-notice';
        notice.className = 'placeholder-text';
        notice.setAttribute('role', 'status');
        document.getElementById('current-stage-tag').parentElement.after(notice);
    }
    notice.setAttribute('role', error ? 'alert' : 'status');
    notice.textContent = text;
    notice.hidden = !text;
}

function showExport(visible) {
    document.getElementById('export-bar').style.display = visible ? 'flex' : 'none';
    if (!visible) document.getElementById('final-audit-hash').innerText = 'NOT_AVAILABLE';
}

function markCurrentProject() {
    document.querySelectorAll('#recent-list button[data-project-id]').forEach(button => {
        if (button.dataset.projectId === currentProjectId) button.setAttribute('aria-current', 'true');
        else button.removeAttribute('aria-current');
    });
}

function beginView(stage, message) {
    currentProjectId = null;
    currentProjectExportable = false;
    markCurrentProject();
    showExport(false);
    setUIState(stage, stage);
    document.getElementById('output-container').textContent = message;
    setNotice('');
    return ++viewEpoch;
}

function setPostPending(pending) {
    postPending = pending;
    const form = document.getElementById('task-form');
    if (form) {
        form.setAttribute('aria-busy', String(pending));
        form.querySelectorAll('button').forEach(button => { button.disabled = pending; });
    }
}

function showProject(data, expectedId, updateObjective) {
    const posture = readProject(data, expectedId);
    renderProjectPosture(posture, data);
    currentProjectId = posture.project_id;
    if (updateObjective) document.getElementById('objective-input').value = posture.objective;
    // A cached view is still useful, but the strict export endpoint cannot
    // export a durable copy already known to be invalid or absent.
    currentProjectExportable = !UNEXPORTABLE_ARTIFACTS.has(data.persisted_artifact_status);
    showExport(currentProjectExportable);
    if (!currentProjectExportable) {
        setNotice('Export unavailable: the durable copy could not be verified.', true);
    }
    markCurrentProject();
}

function escapeHtml(value) {
    return String(value ?? '')
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
}

async function handleRunTask(event) {
    event.preventDefault();
    if (postPending) return;
    const objective = document.getElementById('objective-input').value.trim();
    if (!objective) return;
    const body = JSON.stringify({
        objective,
        domain: document.getElementById('domain-select').value,
        allow_disruptive: document.getElementById('disruptive-toggle').checked
    });
    await submitProject('/api/v1/projects', body);
}

async function handleExampleRun() {
    await submitProject('/api/v1/examples/quick-run', null);
}

async function submitProject(path, body) {
    if (postPending) return;
    const intent = JSON.stringify([path, body]);
    if (unconfirmedIntents.has(intent) && !window.confirm(
        'The previous submission was not confirmed. Check Recent Executions first. Submit a new request anyway?'
    )) return;

    setPostPending(true);
    const epoch = beginView('SUBMITTING', 'Submitting project request…');
    try {
        const response = await fetch(path, {
            method: 'POST',
            redirect: 'error',
            ...(body === null ? {} : { headers: { 'Content-Type': 'application/json' }, body })
        });
        const data = await readJson(response);
        readProject(data);
        unconfirmedIntents.delete(intent);
        if (epoch === viewEpoch) showProject(data, null, body === null);
    } catch (error) {
        // Transport failure or an invalid success response does not prove that the server did nothing.
        const rejected = error instanceof RequestError && [400, 401, 403, 422].includes(error.status);
        if (!rejected) {
            unconfirmedIntents.add(intent);
            if (unconfirmedIntents.size > 32) unconfirmedIntents.delete(unconfirmedIntents.values().next().value);
        }
        if (epoch === viewEpoch) {
            const stage = rejected ? 'REQUEST_REJECTED' : 'OUTCOME_UNCONFIRMED';
            setUIState(stage, stage);
            document.getElementById('output-container').textContent = rejected
                ? 'The request was rejected.'
                : 'No outcome was confirmed. Check Recent Executions before submitting again.';
            setNotice(error.message, true);
        }
    } finally {
        setPostPending(false);
        void loadRecentProjects();
    }
}

function currentAuthoritativeExecution(posture) {
    if (!posture || !Array.isArray(posture.restricted_execution_results)) return null;
    const attemptId = posture.restricted_execution_attempt_id;
    const generation = posture.restricted_execution_generation;
    if (typeof attemptId !== 'string' || !/^attempt-[0-9a-f]{32}$/.test(attemptId)) return null;
    if (!Number.isSafeInteger(generation) || generation < 1) return null;
    const matches = posture.restricted_execution_results.filter(
        r => isRecord(r) && Number.isSafeInteger(r.attempt_generation) && r.attempt_id === attemptId && r.attempt_generation === generation
    );
    return matches.length === 1 ? matches[0] : null;
}

function setUIState(status, stage, posture) {
    const stageTag = document.getElementById('current-stage-tag');
    stageTag.innerText = stage || status;
    
    const steps = ['received', 'structured', 'stratified', 'restricted', 'completed'];
    const stageOrder = {
        'RECEIVED': 0,
        'STRUCTURED': 1,
        'STRATIFIED': 2,
        'RESTRICTED_EXECUTION_VERIFIED': 3,
        'COMPLETED': 4
    };

    const currentIdx = Object.hasOwn(stageOrder, stage) ? stageOrder[stage] : -1;
    const authoritativeExecution = currentAuthoritativeExecution(posture);
    const restrictedVerified = Boolean(
        authoritativeExecution && authoritativeExecution.passed === true && authoritativeExecution.identity_bound === true
    );

    steps.forEach((s, idx) => {
        const el = document.getElementById(`step-${s}`);
        if (!el) return;
        el.classList.remove('active', 'completed');
        if (s === 'restricted' && !restrictedVerified) {
            return;
        }
        if (idx < currentIdx) {
            el.classList.add('completed');
        } else if (idx === currentIdx) {
            el.classList.add('active');
        }
    });

    if (window.causalCanvasInstance) {
        const canvas = window.causalCanvasInstance;
        const candidate = posture?.selected_candidate;
        const validCandidate = isRecord(candidate) && typeof candidate.pathway_name === 'string';
        const visualStage = stage === 'RESTRICTED_EXECUTION_VERIFIED' && restrictedVerified
            ? 'SANDBOX_VERIFIED' : stage;
        canvas.updateStage(visualStage, validCandidate ? posture : null);
        const checkNode = canvas.nodes?.find(node => node.id === 'sandbox');
        if (checkNode) {
            checkNode.label = '04. Restricted check';
            checkNode.sub = restrictedVerified ? 'Bound telemetry' : 'Not verified';
            if (!restrictedVerified) checkNode.status = 'STANDBY';
        }
        if (!validCandidate && canvas.nodes?.[2]) {
            canvas.nodes[2].label = 'Candidate';
            canvas.nodes[2].sub = 'Not selected';
        }
    }
}

function renderProjectPosture(posture, data) {
    setUIState(posture.stage, posture.stage, posture);
    
    const container = document.getElementById('output-container');
    const decomp = posture.decomposition;
    const cand = posture.selected_candidate;
    const ver = posture.verification;
    const rex = currentAuthoritativeExecution(posture);
    const out = posture.final_output;

    const html = `
        <div class="result-section">
            <h4>Project status</h4>
            <div>Workflow: ${escapeHtml(data.workflow_status || 'UNKNOWN')} |
                Completion: ${escapeHtml(data.completion_status || 'UNKNOWN')} |
                Scientific validation: ${escapeHtml(data.scientific_status || 'UNKNOWN')}</div>
            <div>Read source: ${escapeHtml(data.status_source || 'UNKNOWN')} |
                Durable artifact: ${escapeHtml(data.persisted_artifact_status || 'UNKNOWN')}</div>
        </div>

        <div class="result-section">
            <h4>01. Deconstructed Invariants & Mutable Assumptions</h4>
            <div style="font-size: 0.85rem; margin-bottom: 0.5rem;">
                <strong>Domain:</strong> <span class="mono-text">${escapeHtml(decomp ? decomp.domain : 'general')}</span> |
                <strong>Objective:</strong> ${escapeHtml(posture.objective)}
            </div>
            <div class="invariants-grid">
                ${decomp ? (Array.isArray(decomp.invariants) ? decomp.invariants : []).map(inv => `
                    <div style="font-size: 0.8rem; color: #10B981;">&check; [INVARIANT] ${escapeHtml(inv)}</div>
                `).join('') : ''}
                ${decomp ? (Array.isArray(decomp.mutable_assumptions) ? decomp.mutable_assumptions : []).map(mut => `
                    <div style="font-size: 0.8rem; color: #94A3B8;">&bull; [MUTABLE ASSUMPTION CHALLENGED] <span style="text-decoration: line-through;">${escapeHtml(mut)}</span></div>
                `).join('') : ''}
            </div>
        </div>

        <div class="result-section">
            <h4>02. Multi-Paradigm Candidate Pathways</h4>
            <div class="candidates-grid">
                ${rows(posture.candidates).map(c => `
                    <div class="candidate-card ${c.is_selected ? 'selected' : ''}">
                        <div class="candidate-header">
                            <span>${escapeHtml(c.pathway_name)}</span>
                            <span class="badge ${c.is_selected ? 'badge-primary' : ''}">${escapeHtml(c.paradigm_type)}</span>
                        </div>
                        <p style="font-size: 0.8rem; color: #94A3B8; margin-bottom: 0.35rem;">${escapeHtml(c.hypothesis)}</p>
                        <div class="candidate-meta mono-text">
                            Feasibility: ${percentage(c.feasibility_score)} | Divergence: ${percentage(c.divergence_score)}
                        </div>
                    </div>
                `).join('')}
            </div>
        </div>

        <div class="result-section">
            <h4>03. Strategy Coverage & Restricted Execution Telemetry</h4>
            <div style="font-size: 0.85rem;">
                <strong>Coverage Verdict:</strong> <span style="font-weight: 700;">${escapeHtml(ver ? ver.verdict : 'NOT_EVALUATED')}</span>
                (Coverage fraction: ${ver ? percentage(ver.confidence_score, 1) : 'N/A'})
            </div>
            <div style="font-size: 0.8rem; color: #94A3B8; margin-top: 0.25rem;">
                ${escapeHtml(ver ? ver.rationale : 'No strategy-coverage evaluation is available.')}
            </div>
            ${rex ? `
                <div style="background: #000; padding: 0.5rem; border-radius: 4px; font-family: monospace; font-size: 0.75rem; color: #00FFCC; margin-top: 0.5rem;">
                    [RESTRICTED EXECUTION ${rex.passed === true ? 'PASS' : rex.passed === false ? 'FAIL' : 'UNKNOWN'} | IDENTITY ${rex.identity_bound === true ? 'BOUND' : 'UNBOUND'}]
                    ${escapeHtml(rex.output_log)} (${escapeHtml(rex.duration_ms ?? 'UNKNOWN')} ms)
                </div>
            ` : ''}
        </div>

        <div class="result-section">
            <h4>04. Empirical Falsification Hypothesis (H0)</h4>
            <div style="font-size: 0.8rem; color: #F59E0B; background: rgba(245, 158, 11, 0.08); padding: 0.6rem; border-radius: 6px; border: 1px solid rgba(245, 158, 11, 0.2);">
                <strong>Falsifiable Null Hypothesis:</strong> ${escapeHtml(out && out.null_hypothesis_h0 ? out.null_hypothesis_h0 : 'NOT_SPECIFIED')}<br>
                <strong>Evaluation:</strong> ${escapeHtml(out && out.h0_evaluation_status ? out.h0_evaluation_status : 'NOT_EVALUATED')}
            </div>
        </div>

        <div class="result-section" style="border-bottom: none;">
            <h4>05. Checkpoint Audit Ledger</h4>
            <div style="font-size: 0.75rem; color: #94A3B8;">
                ${rows(posture.checkpoints).map(chk => `
                    <div>&bull; <strong>[${escapeHtml(chk.stage)}]</strong> <code>${escapeHtml(chk.actor)}</code>: ${escapeHtml(chk.title)} — <em>${escapeHtml(chk.evidence_summary)}</em></div>
                `).join('')}
            </div>
        </div>
    `;

    container.innerHTML = html;

    const digest = out?.audit_sha256;
    document.getElementById('final-audit-hash').innerText =
        typeof digest === 'string' && /^[0-9a-f]{64}$/i.test(digest) ? digest : 'NOT_AVAILABLE';
}

async function handleExportDossier() {
    await exportCurrentProject('md');
}

async function handleExportHtmlDossier() {
    await exportCurrentProject('html');
}

async function exportCurrentProject(format) {
    const id = currentProjectId;
    const epoch = viewEpoch;
    if (!validProjectId(id) || !currentProjectExportable || exportEpoch === epoch) return;
    exportEpoch = epoch;
    try {
        const kind = format === 'html' ? 'html/' : '';
        const response = await fetch('/api/v1/export/dossier/' + kind + encodeURIComponent(id), {
            redirect: 'error'
        });
        let content;
        if (format === 'html') {
            await requireOk(response);
            if (!/^text\/html(?:\s*;|$)/i.test(response.headers.get('content-type') || '')) {
                throw new Error('The server did not return an HTML dossier.');
            }
            content = await response.text();
            const title = content.match(/<title>([^<]*)<\/title>/i)?.[1];
            if (title !== 'SUPRA Technical Dossier — ' + id) {
                throw new Error('The HTML dossier did not identify this project.');
            }
        } else {
            const data = await readJson(response);
            if (data.status !== 'success' || data.project_id !== id
                    || typeof data.markdown_dossier !== 'string' || !data.markdown_dossier.trim()) {
                throw new Error('The Markdown dossier did not identify this project.');
            }
            content = data.markdown_dossier;
        }
        // A download must still belong to the currently visible project when it arrives.
        if (epoch !== viewEpoch || currentProjectId !== id) return;
        const type = format === 'html' ? 'text/html;charset=utf-8' : 'text/markdown;charset=utf-8';
        const url = URL.createObjectURL(new Blob([content], { type }));
        try {
            const link = document.createElement('a');
            link.href = url;
            link.download = 'SUPRA_DOSSIER_' + id + '.' + format;
            link.click();
            setNotice('Dossier download requested.');
        } finally {
            window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        }
    } catch (error) {
        if (epoch === viewEpoch) setNotice('Export not confirmed: ' + error.message, true);
    } finally {
        if (exportEpoch === epoch) exportEpoch = null;
    }
}

function listMessage(text) {
    const message = document.createElement('p');
    message.className = 'placeholder-text';
    message.textContent = text;
    return message;
}

async function loadRecentProjects() {
    const epoch = ++listEpoch;
    const list = document.getElementById('recent-list');
    list.setAttribute('aria-busy', 'true');
    try {
        const data = await readJson(await fetch('/api/v1/projects?limit=5', { redirect: 'error' }));
        if (epoch !== listEpoch) return;
        if (data.status !== 'success' || !Array.isArray(data.projects)
                || !Array.isArray(data.storage_errors)
                || data.projects.some(p => !isRecord(p) || !validProjectId(p.project_id)
                    || typeof p.objective !== 'string' || !PROJECT_STAGES.has(p.stage))) {
            throw new Error('Invalid project list.');
        }
        const items = data.projects.map(p => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'recent-item';
            button.dataset.projectId = p.project_id;
            button.style.width = '100%';
            button.style.color = 'var(--text-primary)';
            button.style.textAlign = 'left';
            if (p.project_id === currentProjectId) button.setAttribute('aria-current', 'true');
            const title = document.createElement('span');
            title.textContent = p.objective.length > 35 ? p.objective.slice(0, 35) + '…' : p.objective;
            const stage = document.createElement('span');
            stage.className = 'mono-text';
            stage.textContent = p.stage;
            button.append(title, stage);
            button.addEventListener('click', () => { void loadProjectById(p.project_id); });
            return button;
        });
        if (data.storage_errors.length) {
            items.unshift(listMessage('List incomplete: storage could not verify some projects.'));
        } else if (items.length === 0) {
            items.push(listMessage('No prior projects.'));
        }
        list.replaceChildren(...items);
    } catch (error) {
        if (epoch === listEpoch) list.replaceChildren(listMessage('Recent projects unavailable: ' + error.message));
    } finally {
        if (epoch === listEpoch) list.setAttribute('aria-busy', 'false');
    }
}

async function loadProjectById(id) {
    if (!validProjectId(id)) {
        setNotice('Invalid project identity.', true);
        return;
    }
    const epoch = beginView('LOADING', 'Reading project…');
    try {
        const data = await readJson(await fetch('/api/v1/projects/' + encodeURIComponent(id), { redirect: 'error' }));
        if (epoch === viewEpoch) showProject(data, id, true);
    } catch (error) {
        if (epoch === viewEpoch) {
            setUIState('READ_UNCONFIRMED', 'READ_UNCONFIRMED');
            document.getElementById('output-container').textContent = 'No project read was confirmed.';
            setNotice(error.message, true);
        }
    }
}

document.addEventListener('DOMContentLoaded', () => {
    void loadRecentProjects();
});
