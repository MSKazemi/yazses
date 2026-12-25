"""The focused-element search is bounded and prefers the active window."""

from types import SimpleNamespace

from yazses.bookmarks import atspi

MOD = SimpleNamespace(STATE_FOCUSED="focused", STATE_ACTIVE="active")


class Node:
    def __init__(self, *states, children=()):
        self.states, self.children = states, children

    def getState(self):
        return SimpleNamespace(contains=lambda flag: flag in self.states)

    def __iter__(self):
        return iter(self.children)


def test_the_active_window_wins_over_a_stale_focus_elsewhere():
    stale, wanted = Node("focused"), Node("focused")
    background = Node(children=[stale])
    front = Node("active", children=[wanted])
    assert atspi._find_focused([[background], [front]], MOD) is wanted


def test_an_endless_tree_is_given_up_on():
    class Endless(Node):
        def __iter__(self):
            while True:
                yield Endless()

    assert atspi._find_focused([[Endless()]], MOD) is None


def test_the_time_budget_stops_the_walk():
    ticks = iter(range(100))
    tree = [[Node(children=[Node(children=[Node("focused")])])]]
    assert atspi._find_focused(tree, MOD, clock=lambda: next(ticks)) is None
