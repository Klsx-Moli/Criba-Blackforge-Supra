import json
import subprocess
from pathlib import Path

APP_JS = Path(__file__).parents[2] / "src" / "supra_agentic" / "web" / "app.js"


def test_ui_html_renderers_escape_dynamic_model_strings():
    source = APP_JS.read_text(encoding="utf-8")
    required = [
        "escapeHtml(posture.objective)",
        "escapeHtml(inv)",
        "escapeHtml(mut)",
        "escapeHtml(c.pathway_name)",
        "escapeHtml(c.paradigm_type)",
        "escapeHtml(c.hypothesis)",
        "escapeHtml(ver ? ver.rationale",
        "escapeHtml(rex.output_log)",
        "escapeHtml(chk.evidence_summary)",
    ]
    for sentinel in required:
        assert sentinel in source
    # The recent-project list no longer interpolates into innerHTML: it builds
    # elements and assigns the truncated objective through textContent, which
    # cannot execute markup. Keep the original intent (objective never reaches
    # an HTML sink unescaped) expressed against the safer implementation.
    assert "title.textContent = p.objective" in source
    assert "innerHTML" not in source[source.index("const items = data.projects.map"):source.index("list.replaceChildren(...items);")]


def test_escape_html_blocks_markup_payload_in_actual_js_helper():
    source = APP_JS.read_text(encoding="utf-8")
    start = source.index("function escapeHtml")
    end = source.index("\n}\n", start) + 3
    helper = source[start:end]
    script = helper + "\nconsole.log(escapeHtml(`<img src=x onerror=alert('x')>&\\\"`));"
    result = subprocess.run(
        ["node", "-e", script], check=True, capture_output=True, text=True
    )
    escaped = result.stdout.strip()
    assert "<img" not in escaped
    assert "onerror=alert" in escaped
    assert "&lt;img" in escaped
    assert "&amp;" in escaped
    assert "&quot;" in escaped


def test_blocked_ui_never_marks_stepper_completion_in_actual_js():
    source = APP_JS.read_text(encoding="utf-8")
    start = source.index("function currentAuthoritativeExecution")
    end = source.index("\nfunction renderProjectPosture", start)
    helper = source[start:end]
    script = r'''
const states = {};
function element(id) {
  if (!states[id]) states[id] = {
    innerText: '',
    classList: {
      values: new Set(),
      remove(...xs) { xs.forEach(x => this.values.delete(x)); },
      add(x) { this.values.add(x); },
      contains(x) { return this.values.has(x); }
    }
  };
  return states[id];
}
const document = { getElementById: element };
const window = {};
''' + helper + r'''
setUIState('BLOCKED', 'BLOCKED', {restricted_execution_results: []});
const stepIds = ['received','structured','stratified','restricted','completed'];
const completed = stepIds.filter(s => element(`step-${s}`).classList.contains('completed'));
console.log(JSON.stringify({tag: element('current-stage-tag').innerText, completed}));
'''
    result = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
    observed = json.loads(result.stdout)
    assert observed == {"tag": "BLOCKED", "completed": []}


def test_ui_restricted_step_uses_current_attempt_not_last_historical_result():
    prefix = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const states = {};
function element(id) {
  if (!states[id]) states[id] = {
    innerText: '',
    classList: {
      values: new Set(),
      remove(...xs) { xs.forEach(x => this.values.delete(x)); },
      add(x) { this.values.add(x); },
      contains(x) { return this.values.has(x); }
    }
  };
  return states[id];
}
const document = { getElementById: element, addEventListener() {} };
const window = {};
const context = vm.createContext({document, window, element, console});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
vm.runInContext(`
"""
    suffix = r"""
const currentAttempt = 'attempt-' + 'a'.repeat(32);
const staleAttempt = 'attempt-' + 'b'.repeat(32);
const posture = {
  restricted_execution_attempt_id: currentAttempt,
  restricted_execution_generation: 2,
  restricted_execution_results: [
    {attempt_id: currentAttempt, attempt_generation: 2, passed: true, identity_bound: true},
    {attempt_id: staleAttempt, attempt_generation: 1, passed: false, identity_bound: false}
  ]
};
setUIState('COMPLETED', 'COMPLETED', posture);
const forward = element('step-restricted').classList.contains('completed');
const completedActive = element('step-completed').classList.contains('active');
posture.restricted_execution_results = [
  {attempt_id: currentAttempt, attempt_generation: 2, passed: false, identity_bound: true},
  {attempt_id: staleAttempt, attempt_generation: 1, passed: true, identity_bound: true}
];
setUIState('COMPLETED', 'COMPLETED', posture);
console.log(JSON.stringify({
  restrictedCompleted: forward,
  completedActive,
  staleSuccessIgnored: !element('step-restricted').classList.contains('completed')
}));
`, context);
"""
    result = subprocess.run(
        ["node", "-e", prefix + suffix, str(APP_JS)], check=True, capture_output=True, text=True
    )
    observed = json.loads(result.stdout)
    assert observed == {"restrictedCompleted": True, "completedActive": True, "staleSuccessIgnored": True}



def test_ui_rejects_generation_outside_javascript_safe_integer_range():
    source = APP_JS.read_text(encoding="utf-8")
    start = source.index("function currentAuthoritativeExecution")
    end = source.index("\nfunction setUIState", start)
    helper = source[start:end]
    script = helper + r"""
const id = 'attempt-' + 'a'.repeat(32);
const unsafeA = JSON.parse('{\"g\":9007199254740992}').g;
const unsafeB = JSON.parse('{\"g\":9007199254740993}').g;
const posture = {
  restricted_execution_attempt_id: id,
  restricted_execution_generation: unsafeA,
  restricted_execution_results: [
    {attempt_id: id, attempt_generation: unsafeB, passed: true, identity_bound: true}
  ]
};
console.log(JSON.stringify({
  jsonCollision: unsafeA === unsafeB,
  authority: currentAuthoritativeExecution(posture)
}));
"""
    result = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
    observed = json.loads(result.stdout)
    assert observed["jsonCollision"] is True
    assert observed["authority"] is None
