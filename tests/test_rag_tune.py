from frontdesk.rag.retrieve import GEMINI_KEYWORD_WEIGHT, default_weights
from frontdesk.rag.tune import bootstrap, configs, label


class _Named:
    def __init__(self, name):
        self.name = name


def test_default_weights_follow_the_embedder():
    assert default_weights(_Named("gemini:gemini-embedding-2:384")) == {
        "fts": GEMINI_KEYWORD_WEIGHT
    }
    assert default_weights(_Named("local:minilm")) == {}
    assert default_weights(None) == {}


def test_bootstrap_interval_contains_the_mean_and_is_ordered():
    a = [0.9, 1.0, 0.8, 1.0, 0.7, 1.0]
    b = [0.5, 0.9, 0.8, 0.6, 0.7, 0.9]
    mean, lo, hi = bootstrap(a, b, n=500)
    assert lo <= mean <= hi and mean > 0


def test_bootstrap_of_identical_scores_is_zero():
    assert bootstrap([0.5, 1.0], [0.5, 1.0], n=100) == (0.0, 0.0, 0.0)


def test_grid_includes_the_current_default_and_dense_only():
    names = [label(c) for c in configs()]
    assert "dense" in names and "hybrid keyword weight 1.0, rrf k 60" in names
