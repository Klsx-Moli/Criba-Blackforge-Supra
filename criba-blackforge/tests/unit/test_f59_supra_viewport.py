from types import SimpleNamespace

import pytest
from criba.ui.supra_viewport import reveal_supra_viewport, select_supra_tab


class Label:
    def __init__(self, value):
        self.value = value
        self.visible = True

    def text(self):
        return self.value

    def isVisibleTo(self, root):
        return self.visible


class Scroll:
    def __init__(self, label, events):
        self.label = label
        self.events = events
        self.root = SimpleNamespace(isAncestorOf=lambda child: child is label,
                                    layout=lambda: SimpleNamespace(activate=self.activate))

    def activate(self):
        self.events.append(('layout', self.label.value))

    def widget(self):
        return self.root

    def ensureWidgetVisible(self, label, x, y):
        self.events.append(('scroll', label.value))


def rig():
    events, pending = [], []
    title, summary, status = Label('SUPRA p'), Label('final report'), Label('actual')
    win = SimpleNamespace(refs={'ideaTitle': title, 'ideaSummary': summary},
                          candidates_scroll=Scroll(title, events),
                          right_panel_scroll=Scroll(status, events),
                          right_panel=SimpleNamespace(supra_result_status=status),
                          candidates=SimpleNamespace(interpretation_index=0),
                          invent_sheet={'run_id': 'r'}, packet={}, problem='p')
    return win, events, pending


def test_reveal_after_layout_and_one_deferred_pass():
    win, events, pending = rig()
    reveal_supra_viewport(win, enqueue=pending.append)
    expected = [('layout', 'SUPRA p'), ('scroll', 'SUPRA p'), ('layout', 'actual'), ('scroll', 'actual')]
    assert events == expected
    assert len(pending) == 1
    pending.pop()()
    assert events == expected * 2


@pytest.mark.parametrize('change', ['sheet', 'packet', 'problem', 'run', 'selection', 'candidate_widget',
                                    'vertical', 'restore', 'batch', 'title', 'summary', 'refs', 'side', 'center',
                                    'status', 'status_text'])
def test_queued_pass_cannot_scroll_different_presentation(change):
    win, events, pending = rig()
    reveal_supra_viewport(win, enqueue=pending.append)
    events.clear()
    if change == 'sheet': win.invent_sheet = dict(win.invent_sheet)
    elif change == 'packet': win.packet = {}
    elif change == 'problem': win.problem = 'other'
    elif change == 'run': win.invent_sheet['run_id'] = 'new'
    elif change == 'selection': win.candidates.interpretation_index = 1
    elif change == 'candidate_widget': win.candidates = SimpleNamespace(interpretation_index=0)
    elif change in {'vertical', 'restore'}: setattr(win, f'_supra_{change}_token', object())
    elif change == 'batch': win._supra_batch_recovery_token = object()
    elif change == 'title': win.refs['ideaTitle'].value = 'new'
    elif change == 'summary': win.refs['ideaSummary'].value = 'new'
    elif change == 'refs': win.refs['ideaTitle'] = Label('SUPRA p')
    elif change == 'side': win.right_panel_scroll = None
    elif change == 'center': win.candidates_scroll = None
    elif change == 'status': win.right_panel.supra_result_status = Label('actual')
    elif change == 'status_text': win.right_panel.supra_result_status.value = 'new'
    pending.pop()()
    assert events == []


def test_new_reveal_supersedes_even_identical_old_presentation():
    win, events, pending = rig()
    reveal_supra_viewport(win, enqueue=pending.append)
    reveal_supra_viewport(win, enqueue=pending.append)
    events.clear()
    pending[0]()
    assert events == []
    pending[1]()
    assert len(events) == 4


def test_no_scroll_hidden_or_unrelated_widget():
    win, events, pending = rig()
    win.refs['ideaTitle'].visible = False
    win.right_panel_scroll.root.isAncestorOf = lambda child: False
    reveal_supra_viewport(win, enqueue=pending.append)
    pending[0]()
    assert events == []


def test_destroyed_qt_window_does_not_raise_delayed_callback():
    win, events, pending = rig()
    reveal_supra_viewport(win, enqueue=pending.append)
    def destroyed(): raise RuntimeError('deleted QObject')
    win.refs['ideaTitle'].text = destroyed
    pending[0]()


def test_classic_window_without_scroll_does_not_enqueue():
    win, events, pending = rig()
    del win.candidates_scroll, win.right_panel_scroll
    reveal_supra_viewport(win, enqueue=pending.append)
    assert not pending and not events


@pytest.mark.parametrize('expanded', [False, True])
def test_supra_tab_revealed_before_selection(expanded):
    events = []
    candidates = SimpleNamespace(details_expanded=expanded, supra_output=object())
    def toggle():
        events.append('expand')
        candidates.details_expanded = True
    def select(widget):
        assert widget is candidates.supra_output and candidates.details_expanded
        events.append('select')
    candidates._toggle_details = toggle
    candidates.output_tabs = SimpleNamespace(setCurrentWidget=select)
    select_supra_tab(candidates)
    assert events == (['select'] if expanded else ['expand', 'select'])
