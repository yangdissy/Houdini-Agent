import threading
import time

from houdini_agent.utils import embedding


def test_get_embedder_initializes_once_across_threads(monkeypatch):
    created = []
    start = threading.Barrier(8)

    class FakeEmbedder:
        def __init__(self, model_name):
            created.append(model_name)
            time.sleep(0.02)

    monkeypatch.setattr(embedding, '_embedder_instance', None)
    monkeypatch.setattr(embedding, 'LocalEmbedder', FakeEmbedder)

    instances = []

    def load():
        start.wait()
        instances.append(embedding.get_embedder())

    threads = [threading.Thread(target=load) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert created == [embedding.DEFAULT_MODEL]
    assert len({id(instance) for instance in instances}) == 1