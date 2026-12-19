import math

import torch

from llmserve import corpus, model


def test_training_reduces_loss_well_below_uniform(tok):
    ids = tok.encode(corpus.generate(1500, seed=1))
    net = model.TinyGPT(tok.vocab_size, dim=48, layers=1)
    loss = model.train(net, ids, steps=120, seed=0)
    assert loss < 0.5 * math.log(tok.vocab_size)


def test_greedy_generation_is_repeatable(model_dir, tok):
    net = model.TinyGPT.load(model_dir)
    prompt = tok.encode("the service returned")
    a = list(net.generate(prompt, 12))
    assert a == list(net.generate(prompt, 12)) and len(a) == 12
    assert all(0 <= t < tok.vocab_size for t in a)


def test_sampling_depends_on_the_seed_only(model_dir, tok):
    net = model.TinyGPT.load(model_dir)
    prompt = tok.encode("the worker")
    runs = [tuple(net.generate(prompt, 16, temperature=1.0, seed=s)) for s in (1, 1, 2, 3, 4)]
    assert runs[0] == runs[1]
    assert len(set(runs)) > 1


def test_model_learned_the_sentence_shape(model_dir, tok):
    """After 'subject verb' the corpus always continues with an object starting ' a' or ' an'."""
    net = model.TinyGPT.load(model_dir)
    for prompt in corpus.prompts(10, seed=4):
        text = tok.decode(list(net.generate(tok.encode(prompt), 3)))
        assert text.startswith((" a ", " an ")), (prompt, text)


def test_long_prompts_are_truncated_to_the_context(model_dir, tok):
    net = model.TinyGPT.load(model_dir)
    ids = tok.encode(corpus.generate(40, seed=5))
    assert len(ids) > net.context
    assert len(list(net.generate(ids, 4))) == 4


def test_save_and_load_give_the_same_logits(model_dir, tmp_path, tok):
    net = model.TinyGPT.load(model_dir)
    net.save(tmp_path / "copy")
    again = model.TinyGPT.load(tmp_path / "copy")
    x = torch.tensor([tok.encode("the cache handled a request")])
    assert torch.equal(net(x), again(x))


def test_causality(model_dir, tok):
    """Changing a later token must not change the logits at earlier positions."""
    net = model.TinyGPT.load(model_dir)
    a = torch.tensor([tok.encode("the cache handled a request under load")])
    b = a.clone()
    b[0, -1] = (b[0, -1] + 1) % tok.vocab_size
    assert torch.allclose(net(a)[0, :-1], net(b)[0, :-1], atol=1e-6)
