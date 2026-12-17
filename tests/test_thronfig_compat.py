"""Pins pre-existing Thronfig behavior so new features stay backward-compatible."""

import json
import sys
from dataclasses import dataclass, field
from typing import Dict, Literal, Mapping, Optional, Sequence, Tuple

import pytest

import thronf
from thronf import (
    ConfigDoesNotTypecheck,
    Thronfig,
    ThronfigDefaultBehavior,
)


@dataclass
class Subfig(Thronfig):
    greeting: str


@dataclass
class ExampleFig(Thronfig):
    num: int
    nums: Sequence[int]
    opt: Optional[Subfig]
    optseqopt: Optional[Sequence[Optional[Subfig]]]
    arr2d: Sequence[Sequence[int]]
    arr2dsub: Sequence[Sequence[Subfig]]


TESTFIG_DICT = {
    "num": 1,
    "nums": [1, 2, 3],
    "opt": {"greeting": "hi"},
    "optseqopt": [None, {"greeting": "yo"}],
    "arr2d": [[1, 2], [3]],
    "arr2dsub": [[{"greeting": "a"}], []],
}


@dataclass
class WithDefaults(Thronfig):
    x: float = 1.5
    mode: Literal["a", "b"] = "a"
    pair: Tuple[int, str] = (1, "one")
    names: Mapping[str, int] = field(default_factory=dict)
    sub: Subfig = field(default_factory=lambda: Subfig("hello"))


@dataclass
class Inner(Thronfig):
    x: int = 1
    y: int = 2


@dataclass
class Outer(Thronfig):
    inner: Inner = field(default_factory=lambda: Inner(x=5))


@dataclass
class WithPost(Thronfig):
    a: int = 0
    doubled: int = 0

    def __post_typecheck__(self):
        self.doubled = 2 * self.a


def test_from_dict_converts_nested():
    cfg = ExampleFig.from_dict(TESTFIG_DICT)
    assert cfg.num == 1
    assert cfg.nums == (1, 2, 3)
    assert cfg.opt == Subfig("hi")
    assert cfg.optseqopt == (None, Subfig("yo"))
    assert cfg.arr2d == ((1, 2), (3,))
    assert cfg.arr2dsub == ((Subfig("a"),), ())


def test_to_dict_and_json_roundtrip():
    cfg = ExampleFig.from_dict(TESTFIG_DICT)
    d = cfg.to_dict()
    # to_dict keeps tuples (as dataclasses.asdict did)
    assert d["nums"] == (1, 2, 3)
    assert d["opt"] == {"greeting": "hi"}
    assert ExampleFig.from_json_string(cfg.to_json_string()) == cfg
    assert json.loads(cfg.to_json_string(pretty=True)) == json.loads(cfg.to_json_string())


def test_save_and_load_file(tmp_path):
    cfg = ExampleFig.from_dict(TESTFIG_DICT)
    p = tmp_path / "c.json"
    cfg.save_to_json_file(p)
    assert ExampleFig.load_from_json_file(p) == cfg
    patch = tmp_path / "patch.json"
    patch.write_text(json.dumps({"opt": {"greeting": "patched"}}))
    assert ExampleFig.load_from_json_file(p, json_patch_fname=str(patch)).opt == Subfig(
        "patched"
    )


def test_defaults_and_int_to_float():
    cfg = WithDefaults.from_dict({"x": 3})
    assert cfg.x == 3.0 and isinstance(cfg.x, float)
    assert cfg.mode == "a"
    assert cfg.pair == (1, "one")
    assert cfg.sub == Subfig("hello")
    assert WithDefaults.make_default() == WithDefaults()


def test_make_default_dict_quirk_preserved():
    # pre-existing behavior: class-level defaults of the nested Thronfig win over the
    # values set by the default_factory instance
    assert Outer.make_default_dict() == {"inner": {"x": 1, "y": 2}}
    assert Outer.from_dict({"inner": {"y": 9}}).inner == Inner(1, 9)


def test_patch_dict():
    cfg = WithDefaults.from_dict({"sub": {"greeting": "a"}}, patch_dict={"mode": "b"})
    assert cfg.mode == "b" and cfg.sub.greeting == "a"


def test_errors():
    with pytest.raises(ConfigDoesNotTypecheck):
        WithDefaults.from_dict({"mode": "c"})
    with pytest.raises(ConfigDoesNotTypecheck):
        WithDefaults.from_dict({"pair": [1, 2]})
    with pytest.raises(ConfigDoesNotTypecheck, match="no default declared"):
        Subfig.from_dict({})
    with pytest.raises(ConfigDoesNotTypecheck):
        ExampleFig.from_dict({**TESTFIG_DICT, "nums": "abc"})
    with pytest.raises(ConfigDoesNotTypecheck, match="Union"):
        ExampleFig.from_dict({**TESTFIG_DICT, "opt": 5})


def test_bad_annotation():
    @dataclass
    class BadKey(Thronfig):
        d: Dict[Tuple[int, int], int] = field(default_factory=dict)

    # was a bare TypeError before; BadTypeAnnotation subclasses TypeError
    with pytest.raises(TypeError):
        BadKey.from_dict({"d": {}})


def test_unknown_fields_ignored_by_default():
    cfg = WithDefaults.from_dict({"x": 2.0, "bogus": 1, "sub": {"greeting": "g", "z": 0}})
    assert cfg.x == 2.0 and cfg.sub == Subfig("g")


def test_post_typecheck():
    assert WithPost.from_dict({"a": 4}).doubled == 8


def test_typecheck_and_convert_inplace():
    cfg = WithDefaults()
    cfg.x = 2  # type: ignore[assignment]
    cfg.sub = {"greeting": "d"}  # type: ignore[assignment]
    cfg.typecheck_and_convert()
    assert cfg.x == 2.0 and isinstance(cfg.x, float)
    assert cfg.sub == Subfig("d")


def test_parse_args(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(TESTFIG_DICT))
    cfg, ns = ExampleFig.parse_args(
        "config",
        ["--config", str(p), "--num", "7", "--nums", "4", "5", "--opt.greeting", "hey"],
    )
    assert cfg.num == 7
    assert cfg.nums == (4, 5)
    assert cfg.opt == Subfig("hey")
    cfg2, _ = ExampleFig.parse_args("config", ["--config", str(p), "--opt", "None"])
    assert cfg2.opt is None


def test_parse_args_without_file():
    cfg, _ = WithDefaults.parse_args("config", ["--mode", "b", "--pair", "3", "three"])
    assert cfg.mode == "b"
    assert cfg.pair == (3, "three")


def test_patch_from_command_line_args():
    cfg = WithDefaults()
    remains = cfg.patch_from_command_line_args(["--x", "9", "--sub.greeting", "cli"])
    assert remains == []
    assert cfg.x == 9.0 and cfg.sub == Subfig("cli")


def test_default_behavior_flags_exist():
    assert ThronfigDefaultBehavior.ignore_unknown_fields is True
    assert thronf.resolve_type(int) is int


def test_stray_union_tag_key_is_ignored():
    # a "__type__" key outside of a Union is dropped like an unknown field
    cfg = WithDefaults.from_dict({"sub": {"greeting": "g", "__type__": "Other"}})
    assert cfg.sub == Subfig("g")


def test_thronfigure(monkeypatch):
    from thronf import thronfigure

    seen = []

    @thronfigure
    def main(config: WithDefaults):
        seen.append(config)
        return config.x

    monkeypatch.setattr(sys, "argv", ["prog", "--x", "4", "--sub.greeting", "yo"])
    assert main() == 4.0
    assert seen[0].sub == Subfig("yo")

    @thronfigure
    def main_str(config: "WithDefaults"):
        return config.mode

    monkeypatch.setattr(sys, "argv", ["prog", "--mode", "b"])
    assert main_str() == "b"


def test_parse_args_required_when_no_file(monkeypatch, capsys):
    monkeypatch.setattr(
        ThronfigDefaultBehavior,
        "catch_missing_arguments_during_typecheck_not_argparse",
        False,
    )
    with pytest.raises(SystemExit) as exc:
        Subfig.parse_args("config", [])
    assert exc.value.code == 2
    assert "--greeting" in capsys.readouterr().err
    cfg, _ = Subfig.parse_args("config", ["--greeting", "hi"])
    assert cfg == Subfig("hi")


def test_parse_args_map_namespace_fields():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?")
    cfg, ns = Subfig.parse_args(
        "config",
        ["bob"],
        extend_existing_parser=parser,
        map_namespace_fields_to_config_fields={"name": "greeting"},
    )
    assert cfg == Subfig("bob")
    assert ns.name == "bob"
