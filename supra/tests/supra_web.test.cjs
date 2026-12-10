'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../src/supra_agentic/web/app.js'), 'utf8');

function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return { promise, resolve };
}

function response(payload, status = 200, mime = 'application/json') {
    return {
        ok: status >= 200 && status < 300,
        status,
        headers: { get: key => key === 'content-type' ? mime : null },
        json: async () => {
            if (mime !== 'application/json') throw Error('Not JSON');
            return payload;
        },
        text: async () => String(payload)
    };
}

function posture(projectId, stage = 'BLOCKED') {
    return {
        project_id: projectId,
        stage,
        scientific_status: 'NOT_VALIDATED',
        posture: { project_id: projectId, objective: 'Objective ' + projectId, stage, checkpoints: [] }
    };
}

function listing(projects = [], storageErrors = []) {
    return response({ status: 'success', projects, storage_errors: storageErrors });
}

function harness(handler) {
    const ids = new Map(), downloads = [], calls = [], revoked = [], htmlWrites = [];
    let allowResubmission = false;
    const confirmations = [];
    function element(tag = '') {
        const nodes = [], attrs = {}, classes = new Set();
        let html = "";
        return {
            tag, nodes, attrs, classes, children: [],
            dataset: {}, style: {}, value: '', textContent: '', innerText: '',
            get innerHTML() { return html; },
            set innerHTML(value) { html = value; htmlWrites.push({ tag, value }); },
            disabled: false, hidden: false,
            classList: {
                add: (...names) => names.forEach(name => classes.add(name)),
                remove: (...names) => names.forEach(name => classes.delete(name)),
            },
            parentElement: { after: node => ids.set(node.id, node) },
            append(...items) { this.children.push(...items); },
            replaceChildren(...items) { this.children = items; },
            setAttribute(name, val) { attrs[name] = val; },
            removeAttribute(name) { delete attrs[name]; },
            addEventListener(name, fn) { this[name] = fn; },
            querySelectorAll: () => nodes,
        };
    }
    const byId = id => ids.get(id);
    for (const id of [
        'current-stage-tag', 'export-bar', 'final-audit-hash', 'output-container',
        'objective-input', 'domain-select', 'disruptive-toggle', 'task-form', 'recent-list',
        'step-received', 'step-structured', 'step-stratified', 'step-restricted', 'step-completed'
    ]) ids.set(id, element());
    byId('objective-input').value = 'Test objective';
    byId('domain-select').value = 'general';
    byId('task-form').nodes.push(element('button'), element('button'));
    const window = {
        confirm(message) { confirmations.push(message); return allowResubmission; },
        setTimeout(fn) { fn(); },
    };
    const context = vm.createContext({
        document: {
            getElementById: byId,
            createElement(tag) {
                const node = element(tag);
                if (tag === 'a') node.click = () => downloads.push(node.download);
                return node;
            },
            querySelectorAll: () => byId('recent-list').children.filter(el => el.tag === 'button'),
            addEventListener() {}
        },
        window,
        URL: {
            createObjectURL: () => 'blob:fake',
            revokeObjectURL: url => revoked.push(url),
        },
        Blob,
        fetch: async (target, options) => {
            calls.push([target, options]);
            const result = handler(target, options);
            if (result === undefined && target === '/api/v1/projects?limit=5') return listing();
            if (result === undefined) throw Error('Unexpected mocked route: ' + target);
            return result;
        },
    });
    vm.runInContext(source, context);
    return {
        byId, downloads, calls, revoked, confirmations, htmlWrites,
        allowResubmission: () => { allowResubmission = true; },
        eval: expression => vm.runInContext(expression, context),
    };
}

test('retains the newest GET, ignores a late GET and refuses an unrelated project identity', async () => {
    const first = deferred(), second = deferred();
    const env = harness(url => ({
        '/api/v1/projects/A': first.promise,
        '/api/v1/projects/B': second.promise,
        '/api/v1/projects/C': response(posture('Other'))
    })[url]);
    const old = env.eval("loadProjectById('A')");
    const latest = env.eval("loadProjectById('B')");
    second.resolve(response(posture('B')));
    await latest;
    first.resolve(response(posture('A')));
    await old;
    assert.equal(env.eval('currentProjectId'), 'B');
    assert.equal(env.byId('objective-input').value, 'Objective B');
    assert.equal(env.byId('current-stage-tag').innerText, 'BLOCKED');

    await env.eval("loadProjectById('C')");
    assert.equal(env.eval('currentProjectId'), null);
    assert.equal(env.byId('export-bar').style.display, 'none');
    assert.equal(env.byId('current-stage-tag').innerText, 'READ_UNCONFIRMED');
});

test('both POST buttons share one pending request and late POST cannot replace a chosen GET', async () => {
    const pending = deferred();
    const env = harness((url, opts) => opts?.method === 'POST' ? pending.promise
        : url.endsWith('/B') ? response(posture('B')) : undefined);
    const submit = env.eval('handleRunTask({preventDefault() {}})');
    assert.deepEqual(env.byId('task-form').nodes.map(x => x.disabled), [true, true]);
    await env.eval('handleExampleRun()');
    await env.eval('handleRunTask({preventDefault() {}})');
    assert.equal(env.calls.filter(([, o]) => o?.method === 'POST').length, 1);
    await env.eval("loadProjectById('B')");
    pending.resolve(response(posture('A', 'COMPLETED'), 201));
    await submit;
    assert.equal(env.eval('currentProjectId'), 'B');
    assert.deepEqual(env.byId('task-form').nodes.map(x => x.disabled), [false, false]);
});

test('uncertain POST is not a failed workflow or automatically retried', async () => {
    const env = harness((url, opts) => opts?.method === 'POST'
        ? response('server unavailable', 504, 'text/plain') : undefined);
    await env.eval('handleRunTask({preventDefault() {}})');
    assert.equal(env.byId('current-stage-tag').innerText, 'OUTCOME_UNCONFIRMED');
    assert.match(env.byId('supra-operation-notice').textContent, /HTTP 504/);
    await env.eval('handleRunTask({preventDefault() {}})');
    assert.equal(env.calls.filter(([, o]) => o?.method === 'POST').length, 1);
    assert.match(env.confirmations[0], /not confirmed/);
    env.allowResubmission();
    await env.eval('handleRunTask({preventDefault() {}})');
    assert.equal(env.calls.filter(([, o]) => o?.method === 'POST').length, 2);
});

test('an authorization error is a rejected request, not completion or invented result', async () => {
    const env = harness((url, opts) => opts?.method === 'POST'
        ? response({detail: 'Authorization required'}, 401) : undefined);
    await env.eval('handleExampleRun()');
    assert.equal(env.byId('current-stage-tag').innerText, 'REQUEST_REJECTED');
    assert.match(env.byId('supra-operation-notice').textContent, /HTTP 401/);
    assert.equal(env.eval('currentProjectId'), null);
    assert.equal(env.byId('export-bar').style.display, 'none');
});

test('recent list distinguishes evidence gaps, empty state and errors', async () => {
    let payload = listing([{ project_id: 'P', objective: '<b>literal</b>', stage: 'BLOCKED' }], [{}]);
    const env = harness(url => url.includes('?limit=5') ? payload : undefined);
    await env.eval('loadRecentProjects()');
    const [warn, button] = env.byId('recent-list').children;
    assert.match(warn.textContent, /List incomplete/);
    assert.equal(button.tag, 'button');
    assert.equal(button.type, 'button');
    assert.equal(button.children[0].textContent, '<b>literal</b>');
    assert.equal(typeof button.click, 'function');
    payload = listing();
    await env.eval('loadRecentProjects()');
    assert.match(env.byId('recent-list').children[0].textContent, /No prior projects/);
    payload = response('Forbidden', 403, 'text/plain');
    await env.eval('loadRecentProjects()');
    assert.match(env.byId('recent-list').children[0].textContent, /HTTP 403/);
});

test('older list responses cannot replace newer states and malformed project IDs do not trigger IO', async () => {
    const first = deferred();
    let listingCalls = 0;
    const env = harness(url => url.includes('?limit=5') && ++listingCalls === 1
        ? first.promise : listing());
    const old = env.eval('loadRecentProjects()');
    await env.eval('loadRecentProjects()');
    first.resolve(listing([{project_id: 'P', objective: 'Old row', stage: 'BLOCKED'}]));
    await old;
    assert.match(env.byId('recent-list').children[0].textContent, /No prior projects/);
    await env.eval("loadProjectById('A/B')");
    assert.equal(env.calls.length, 2);
    assert.match(env.byId('supra-operation-notice').textContent, /Invalid project identity/);
});

test('both exports require the current project, validate media and identity, and release URL', async () => {
    let md = response({ status: 'success', project_id: 'Wrong', markdown_dossier: '# wrong' });
    let html = response('<title>SUPRA Technical Dossier — B</title>', 200, 'text/html');
    const env = harness(url => url.includes('/html/') ? html : url.includes('/export/') ? md
        : url.endsWith('/A') ? response(posture('A')) : undefined);
    await env.eval("loadProjectById('A')");
    await env.eval('handleExportDossier()');
    await env.eval('handleExportHtmlDossier()');
    assert.deepEqual(env.downloads, []);
    assert.match(env.byId('supra-operation-notice').textContent, /not identify/);
    md = response({ status: 'success', project_id: 'A', markdown_dossier: '# dossier' });
    html = response('<title>SUPRA Technical Dossier — A</title>', 200, 'text/html; charset=utf-8');
    await env.eval('handleExportDossier()');
    await env.eval('handleExportHtmlDossier()');
    assert.deepEqual(env.downloads, ['SUPRA_DOSSIER_A.md', 'SUPRA_DOSSIER_A.html']);
    assert.equal(env.revoked.length, 2);
    html = response('<title>SUPRA Technical Dossier — A</title>', 200, 'text/plain');
    await env.eval('handleExportHtmlDossier()');
    assert.equal(env.downloads.length, 2);
    assert.match(env.byId('supra-operation-notice').textContent, /did not return an HTML dossier/);
});

test('late export does not hand over a file from a replaced view', async () => {
    const pending = deferred();
    const env = harness(url => url.includes('/export/') ? pending.promise
        : response(posture(url.split('/').pop())));
    await env.eval("loadProjectById('A')");
    const download = env.eval('handleExportDossier()');
    await env.eval("loadProjectById('B')");
    pending.resolve(response({ status: 'success', project_id: 'A', markdown_dossier: '# old' }));
    await download;
    assert.deepEqual(env.downloads, []);
    assert.equal(env.eval('currentProjectId'), 'B');
});

test('completed historical workflow does not claim an unsupported restricted pass', async () => {
    const data = posture('A', 'COMPLETED');
    data.posture.restricted_execution_attempt_id = 'attempt-' + '0'.repeat(32);
    data.posture.restricted_execution_generation = 1;
    data.posture.restricted_execution_results = [{ attempt_id: data.posture.restricted_execution_attempt_id,
        attempt_generation: 1, passed: 'true', identity_bound: true, duration_ms: '<b>x</b>' }];
    const env = harness(() => response(data));
    env.eval("window.causalCanvasInstance = {nodes: [{},{},{},{id:'sandbox'}], updateStage(stage) { this.nodes[3].status = stage; }}");
    await env.eval("loadProjectById('A')");
    assert.equal(env.byId('current-stage-tag').innerText, 'COMPLETED');
    assert.equal(env.byId('step-restricted').classes.size, 0);
    assert.match(env.byId('output-container').innerHTML, /RESTRICTED EXECUTION UNKNOWN/);
    assert.match(env.byId('output-container').innerHTML, /&lt;b&gt;x&lt;\/b&gt;/);
    assert.equal(env.eval("window.causalCanvasInstance.nodes[3].status"), 'STANDBY');
    assert.equal(env.eval("window.causalCanvasInstance.nodes[3].sub"), 'Not verified');
});

test('unverified durable copies remain readable but cannot be exported from the web view', async () => {
    for (const artifact of ['UNVERIFIABLE', 'MISSING', 'DIVERGES_FROM_CACHE']) {
        // Provide the real non-strict read's cache verdict and a valid project identity.
        const bad = harness(url => url.includes('/export/') ? response('Unexpected export',500) :
            response({...posture('project-a'), status_source:'LIVE_CACHE',
                persisted_artifact_status:artifact}));
        await bad.eval("loadProjectById('project-a')");
        assert.equal(bad.byId('export-bar').style.display, 'none');
        assert.match(bad.byId('output-container').innerHTML, new RegExp(artifact));
        assert.match(bad.byId('supra-operation-notice').textContent, /export.*unavailable/i);
        await bad.eval('handleExportDossier()');
        await bad.eval('handleExportHtmlDossier()');
        assert.equal(bad.calls.filter(([url]) => url.includes('/export/')).length, 0);
        assert.equal(bad.downloads.length, 0);
    }
});


test('recent titles render literally, independently of length, without an HTML write', async () => {
    const short = '<b>literal & text</b>';
    const long = '<strong>' + 'c'.repeat(40) + '</strong>';
    const env = harness(() => listing([
        { project_id: 'Short', objective: short, stage: 'RECEIVED' },
        { project_id: 'Long', objective: long, stage: 'COMPLETED' }
    ]));
    await env.eval('loadRecentProjects()');
    const [shortItem, longItem] = env.byId('recent-list').children;
    assert.equal(shortItem.tag, 'button');
    assert.equal(shortItem.children[0].textContent, short);
    assert.equal(longItem.children[0].textContent, long.slice(0, 35) + '…');
    assert.equal(longItem.children[1].textContent, 'COMPLETED');
    assert.deepEqual(env.htmlWrites, []);
});
