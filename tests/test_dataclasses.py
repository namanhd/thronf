"""Plain (non-Thronfig) dataclass support: thronf.load / dump / loads / dumps."""

import enum
import json
import math
import sys
from dataclasses import FrozenInstanceError, dataclass, field
from typing import (
    Annotated,
    Any,
    Dict,
    FrozenSet,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

import pytest

import thronf
from thronf import (
    BadTypeAnnotation,
    ConfigDoesNotTypecheck,
    Thronfig,
    ThronfigDefaultBehavior,
)

from future_models import Branch, Leaf, Node, Tree

requires_py310 = pytest.mark.skipif(
    sys.version_info < (3, 10), reason="PEP 604 `X | Y` string annotations need 3.10+"
)


def roundtrip(cls, obj, **dump_kwargs):
    """dump -> json string -> json parse -> load"""
    s = json.dumps(thronf.dump(obj, **dump_kwargs))
    return thronf.load(cls, json.loads(s))


# ------------------------------------------------------------------------------------------
# 1. plain dataclasses


@dataclass
class Inner:
    x: int = 1
    y: float = 2.0


@dataclass
class Outer:
    name: str
    inner: Inner = field(default_factory=Inner)
    maybe: Optional[Inner] = None


@dataclass
class FactoryDefault:
    inner: Inner = field(default_factory=lambda: Inner(x=5))


def test_load_plain_dataclass_nested_with_defaults():
    obj = thronf.load(Outer, {"name": "a", "inner": {"x": 3}})
    assert obj == Outer("a", Inner(3, 2.0))
    assert isinstance(obj.inner.y, float)
    assert thronf.load(Outer, {"name": "b", "maybe": {"y": 4}}).maybe == Inner(1, 4.0)


def test_load_empty_equals_constructor_defaults():
    assert thronf.load(Inner, {}) == Inner()
    # plain dataclasses use their own constructor defaults, so default_factory values stay
    assert thronf.load(FactoryDefault, {}) == FactoryDefault()
    assert thronf.load(FactoryDefault, {}).inner.x == 5


def test_missing_required_field():
    with pytest.raises(ConfigDoesNotTypecheck, match="no default declared"):
        thronf.load(Outer, {})


def test_wrong_type():
    with pytest.raises(ConfigDoesNotTypecheck, match=r"Outer\.inner\.x"):
        thronf.load(Outer, {"name": "a", "inner": {"x": "nope"}})
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Outer, [1, 2])


def test_load_accepts_instances():
    obj = Outer("a", Inner(2, 3.0))
    assert thronf.load(Outer, obj) == obj


def test_dump_and_strings():
    obj = Outer("a", Inner(3, 0.5))
    assert thronf.dump(obj) == {
        "name": "a",
        "inner": {"x": 3, "y": 0.5},
        "maybe": None,
    }
    assert thronf.loads(Outer, thronf.dumps(obj)) == obj
    assert json.loads(thronf.dumps(obj, indent=2)) == thronf.dump(obj)


def test_dataclass_inside_thronfig():
    @dataclass
    class Cfg(Thronfig):
        inner: Inner = field(default_factory=Inner)
        inners: List[Inner] = field(default_factory=list)

    cfg = Cfg.from_dict({"inner": {"x": 9}, "inners": [{"y": 1}]})
    assert cfg.inner == Inner(9, 2.0)
    assert cfg.inners == [Inner(1, 1.0)]
    assert Cfg.from_json_string(cfg.to_json_string()) == cfg


def test_argparse_nested_plain_dataclass():
    @dataclass
    class Cfg(Thronfig):
        inner: Inner = field(default_factory=Inner)
        tags: List[str] = field(default_factory=list)

    cfg, _ = Cfg.parse_args("config", ["--inner.x", "4", "--tags", "a", "b"])
    assert cfg.inner == Inner(4, 2.0)
    assert cfg.tags == ["a", "b"]


class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"


@dataclass
class WithEnum:
    color: Color = Color.RED


def test_enum():
    assert thronf.dump(WithEnum(Color.BLUE)) == {"color": "blue"}
    assert roundtrip(WithEnum, WithEnum(Color.BLUE)) == WithEnum(Color.BLUE)
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(WithEnum, {"color": "green"})


@dataclass
class WithAnnotated:
    x: Annotated[int, "meta"] = 0
    xs: Annotated[List[Annotated[int, "m"]], "meta"] = field(default_factory=list)


def test_annotated_fields():
    assert thronf.load(WithAnnotated, {"x": 1, "xs": [2]}) == WithAnnotated(1, [2])
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(WithAnnotated, {"x": "a"})


# ------------------------------------------------------------------------------------------
# 2. annotation resolution in the dataclass's own module


def test_future_annotations_nested_and_alias():
    data = {
        "root": {
            "leaves": [{"name": "a"}, {"name": "b", "weight": 2}],
            "pairs": [[1, 2], [3, 4]],
            "best": {"name": "a"},
        },
        "counts": {"1": 10, "2": 20},
        "kind": "pine",
    }
    tree = thronf.load(Tree, data)
    assert tree.root.leaves == [Leaf("a"), Leaf("b", 2.0)]
    assert tree.root.pairs == [(1, 2), (3, 4)]
    assert tree.root.best == Leaf("a")
    assert tree.counts == {1: 10, 2: 20}
    assert tree.kind == "pine"
    assert json.loads(json.dumps(thronf.dump(tree))) == {
        "root": {
            "leaves": [{"name": "a", "weight": 1.0}, {"name": "b", "weight": 2.0}],
            "pairs": [[1, 2], [3, 4]],
            "best": {"name": "a", "weight": 1.0},
        },
        "counts": {"1": 10, "2": 20},
        "kind": "pine",
    }
    assert roundtrip(Tree, tree) == tree


def test_self_referential_string_annotation():
    data = {"value": 1, "children": [{"value": 2, "children": [{"value": 3}]}]}
    node = thronf.load(Node, data)
    assert node == Node(1, [Node(2, [Node(3)])])
    assert roundtrip(Node, node) == node


def test_hints_are_cached():
    from thronf import _field_types, _field_types_cache

    first = _field_types(Branch)
    assert Branch in _field_types_cache
    assert _field_types(Branch) is first
    assert first["best"] == Optional[Leaf]


def test_unresolvable_annotation_raises_bad_type_annotation():
    @dataclass
    class Bad:
        x: "DoesNotExist"  # noqa: F821  # pyright: ignore[reportUndefinedVariable]

    with pytest.raises(BadTypeAnnotation, match="DoesNotExist"):
        thronf.load(Bad, {"x": 1})


# ------------------------------------------------------------------------------------------
# 3. containers


@dataclass
class Containers:
    lst: List[int] = field(default_factory=list)
    tup: Tuple[int, str] = (0, "")
    vartup: Tuple[float, ...] = ()
    seq: Sequence[int] = ()
    st: Set[str] = field(default_factory=set)
    fst: FrozenSet[int] = frozenset()
    int_keys: Dict[int, int] = field(default_factory=dict)
    float_keys: Dict[float, str] = field(default_factory=dict)
    bool_keys: Dict[bool, int] = field(default_factory=dict)
    str_keys: Mapping[str, List[int]] = field(default_factory=dict)
    bare: Mapping = field(default_factory=dict)


def test_container_types():
    data = {
        "lst": [1, 2],
        "tup": [1, "a"],
        "vartup": [1, 2.5, 3],
        "seq": [4, 5],
        "st": ["b", "a", "b"],
        "fst": [3, 1],
        "int_keys": {"1": 2, "-3": 4},
        "float_keys": {"0.1": "x", "inf": "y"},
        "bool_keys": {"true": 1, "false": 0},
        "str_keys": {"a": [1]},
        "bare": {"anything": [1, {"x": None}]},
    }
    c = thronf.load(Containers, data)
    assert c.lst == [1, 2] and type(c.lst) is list
    assert c.tup == (1, "a")
    assert c.vartup == (1.0, 2.5, 3.0)
    assert c.seq == (4, 5) and type(c.seq) is tuple
    assert c.st == {"a", "b"} and type(c.st) is set
    assert c.fst == frozenset({1, 3}) and type(c.fst) is frozenset
    assert c.int_keys == {1: 2, -3: 4}
    assert c.float_keys == {0.1: "x", math.inf: "y"}
    assert c.bool_keys == {True: 1, False: 0}
    assert c.str_keys == {"a": [1]}
    assert c.bare == data["bare"]

    dumped = thronf.dump(c)
    assert dumped["st"] == ["a", "b"]  # sorted for stable output
    assert dumped["int_keys"] == {"1": 2, "-3": 4}
    assert dumped["bool_keys"] == {"true": 1, "false": 0}
    assert dumped["tup"] == (1, "a")  # tuples stay tuples, as asdict did
    assert roundtrip(Containers, c) == c


def test_dict_keys_already_typed():
    c = thronf.load(Containers, {"int_keys": {1: 2}, "bool_keys": {"True": 1}})
    assert c.int_keys == {1: 2} and c.bool_keys == {True: 1}


def test_bad_dict_keys():
    with pytest.raises(ConfigDoesNotTypecheck, match="not a valid int"):
        thronf.load(Containers, {"int_keys": {"x": 1}})
    with pytest.raises(ConfigDoesNotTypecheck, match="not a valid bool"):
        thronf.load(Containers, {"bool_keys": {"yes": 1}})

    @dataclass
    class TupleKeys:
        d: Dict[Tuple[int, int], int] = field(default_factory=dict)

    with pytest.raises(BadTypeAnnotation):
        thronf.load(TupleKeys, {"d": {}})


def test_container_value_errors():
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Containers, {"lst": "abc"})
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Containers, {"st": [[1]]})
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Containers, {"tup": [1, "a", 2]})


def test_load_non_dataclass_types():
    assert thronf.load(List[Inner], [{"x": 2}]) == [Inner(2)]
    assert thronf.load(Dict[int, Inner], {"3": {}}) == {3: Inner()}


def test_tuple_ellipsis_in_thronfig():
    # Tuple[T, ...] used to fail unless it had exactly 2 elements
    @dataclass
    class Cfg(Thronfig):
        xs: Tuple[int, ...] = ()

    assert Cfg.from_dict({"xs": [1, 2, 3]}).xs == (1, 2, 3)


# ------------------------------------------------------------------------------------------
# 4. frozen dataclasses


def test_frozen_top_level():
    leaf = thronf.load(Leaf, {"name": "x", "weight": 3})
    assert leaf == Leaf("x", 3.0)
    with pytest.raises(FrozenInstanceError):
        leaf.name = "y"  # type: ignore[misc]
    assert roundtrip(Leaf, leaf) == leaf


def test_frozen_with_bad_value_still_raises_typecheck_error():
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Leaf, {"name": 1})
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Leaf, {})


# ------------------------------------------------------------------------------------------
# 5./6. custom type hooks and dumping through the type logic


class Vec:
    def __init__(self, *xs: float):
        self.xs = list(xs)

    def __eq__(self, other):
        return isinstance(other, Vec) and self.xs == other.xs


@dataclass
class HasVec:
    v: Vec
    vs: Dict[str, Vec] = field(default_factory=dict)


@pytest.fixture
def vec_hook():
    thronf.register_type(Vec, dump=lambda v: v.xs, load=lambda d: Vec(*d))
    yield
    thronf.unregister_type(Vec)


def test_generic_hook(vec_hook):
    obj = HasVec(Vec(1, 2), {"a": Vec(3)})
    assert thronf.dump(obj) == {"v": [1, 2], "vs": {"a": [3]}}
    assert roundtrip(HasVec, obj) == obj
    # load hook exceptions become typecheck errors
    with pytest.raises(ConfigDoesNotTypecheck, match="hook"):
        thronf.load(HasVec, {"v": 5})


def test_without_hook_custom_type_must_already_be_instance():
    assert thronf.load(HasVec, {"v": Vec(1)}).v == Vec(1)
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(HasVec, {"v": [1]})


@pytest.fixture
def numpy_hooks():
    np = pytest.importorskip("numpy")
    thronf.register_numpy()
    yield np
    thronf.unregister_type(np.ndarray)
    thronf.unregister_type(np.generic)


@requires_py310
def test_ndarray_hook_roundtrip(numpy_hooks):
    np = numpy_hooks
    from dlm_models import PointAnchor

    pt = np.array([0.1, 1 / 3, 1e-300, -2.5e17])
    anchor = PointAnchor(point=pt, arcs=[1, 2])
    dumped = thronf.dump(anchor)
    assert dumped == {"point": pt.tolist(), "arcs": [1, 2]}
    back = roundtrip(PointAnchor, anchor)
    assert isinstance(back.point, np.ndarray)
    assert getattr(back.point, "dtype") == np.float64
    assert np.array_equal(back.point, pt)  # exact, no rounding
    # ints in JSON still load as float64 because of NDArray[np.float64]
    loaded = thronf.load(PointAnchor, {"point": [1, 2, 3]})
    assert isinstance(loaded.point, np.ndarray)
    assert getattr(loaded.point, "dtype") == np.float64
    # the array hook does not swallow values meant for other union branches
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(PointAnchor, {"point": "abc"})
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(PointAnchor, {"point": None})


@requires_py310
def test_plain_register_type_with_numpy():
    # the one-liner a user would write, without register_numpy
    np = pytest.importorskip("numpy")
    from dlm_models import PlaneAnchor, PointAnchor, QuadParams

    thronf.register_type(np.ndarray, dump=lambda a: a.tolist(), load=np.asarray)
    try:
        q = QuadParams(anchors=[PointAnchor(np.array([0.5, 1e-12])), PlaneAnchor()])
        s = thronf.dumps(q, tag_unions=True)
        back = thronf.loads(QuadParams, s)
        assert isinstance(back.anchors[0], PointAnchor)
        assert isinstance(back.anchors[1], PlaneAnchor)
        assert np.array_equal(back.anchors[0].point, [0.5, 1e-12])
    finally:
        thronf.unregister_type(np.ndarray)


def test_numpy_scalars_and_untyped_arrays(numpy_hooks):
    np = numpy_hooks

    @dataclass
    class Untyped:
        a: Any = None
        d: Dict[str, Any] = field(default_factory=dict)

    obj = Untyped(np.arange(3), {"s": np.float32(1.5), "i": np.int64(7)})
    dumped = thronf.dump(obj)
    assert dumped == {"a": [0, 1, 2], "d": {"s": 1.5, "i": 7}}
    json.dumps(dumped)


def test_dump_is_json_serializable_and_floats_exact():
    @dataclass
    class Floats:
        xs: List[float]
        by_id: Dict[int, float] = field(default_factory=dict)

    xs = [0.1 + 0.2, 1e-300, 5e-324, 1.7976931348623157e308, -0.0, math.pi]
    obj = Floats(xs, {1: 0.1, 2: math.inf})
    back = roundtrip(Floats, obj)
    assert back.xs == xs and all(a.hex() == b.hex() for a, b in zip(back.xs, xs))
    assert back.by_id == {1: 0.1, 2: math.inf}
    nan_back = roundtrip(Floats, Floats([math.nan]))
    assert math.isnan(nan_back.xs[0])


@requires_py310
def test_dlm_quad_params_roundtrip(numpy_hooks):
    np = numpy_hooks
    from dlm_models import CreaseParams, PlaneAnchor, PointAnchor, QuadParams

    q = QuadParams(
        target_length=0.25,
        counts={3: 4, 7: 1},
        arcs="slide",
        anchors=[
            PointAnchor(np.array([1.0, 2.0, 3.0]), arcs=[0]),
            PlaneAnchor(normal=(0.0, 1.0, 0.0), offset=2.0),
        ],
        crease=CreaseParams(angle_deg=45.0, low_deg=10.0),
    )
    s = thronf.dumps(q)
    back = thronf.loads(QuadParams, s)
    assert back.counts == {3: 4, 7: 1}
    assert back.crease == CreaseParams(45.0, 10.0)
    assert isinstance(back.anchors[0], PointAnchor)
    assert np.array_equal(back.anchors[0].point, [1.0, 2.0, 3.0])
    assert isinstance(back.anchors[1], PlaneAnchor)
    # normal was a tuple; the first union branch (FloatArray) accepts it on load
    assert np.array_equal(back.anchors[1].normal, [0.0, 1.0, 0.0])
    assert thronf.load(QuadParams, {}) == QuadParams()
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(QuadParams, {"arcs": "nope"})


# ------------------------------------------------------------------------------------------
# 7. unions of dataclasses


@dataclass
class Circle:
    r: float = 1.0


@dataclass
class Square:
    side: float = 1.0


@dataclass
class Drawing:
    shapes: List[Union[Circle, Square]] = field(default_factory=list)
    main: Union[Circle, Square, None] = None


def test_untagged_union_keeps_first_branch_behavior():
    # without tags, the first branch that typechecks wins, so with all-default fields and
    # unknown fields ignored, a Square's dict loads as a Circle (pre-existing behavior)
    d = thronf.load(Drawing, thronf.dump(Drawing([Square(2.0)])))
    assert d.shapes == [Circle(1.0)]
    # with unknown fields rejected, the first branch fails and the second is tried
    d = thronf.load(Drawing, {"shapes": [{"side": 2.0}]}, ignore_unknown_fields=False)
    assert d.shapes == [Square(2.0)]


def test_tagged_union_roundtrip():
    drawing = Drawing([Square(2.0), Circle(3.0)], main=Square(4.0))
    dumped = thronf.dump(drawing, tag_unions=True)
    assert dumped["shapes"][0] == {"__type__": "Square", "side": 2.0}
    assert dumped["main"] == {"__type__": "Square", "side": 4.0}
    assert roundtrip(Drawing, drawing, tag_unions=True) == drawing


def test_tagged_union_errors():
    with pytest.raises(ConfigDoesNotTypecheck, match="names none"):
        thronf.load(Drawing, {"shapes": [{"__type__": "Triangle"}]})
    # outside of a Union the tag is just dropped
    assert thronf.load(Circle, {"__type__": "Square"}) == Circle()
    # the tag is not an unknown field, even when unknown fields are rejected
    assert (
        thronf.load(Circle, {"__type__": "Circle"}, ignore_unknown_fields=False) == Circle()
    )


def test_tag_default_behavior(monkeypatch):
    monkeypatch.setattr(ThronfigDefaultBehavior, "tag_unions_on_dump", True)
    assert thronf.dump(Drawing(main=Circle()))["main"] == {"__type__": "Circle", "r": 1.0}
    monkeypatch.setattr(ThronfigDefaultBehavior, "union_tag_key", "kind")
    assert thronf.dump(Drawing(main=Circle()))["main"] == {"kind": "Circle", "r": 1.0}
    assert thronf.load(Drawing, {"main": {"kind": "Square"}}).main == Square()


def test_single_dataclass_union_not_tagged():
    @dataclass
    class Opt:
        inner: Optional[Inner] = None

    assert thronf.dump(Opt(Inner()), tag_unions=True) == {"inner": {"x": 1, "y": 2.0}}


@dataclass
class LitCircle:
    kind: Literal["circle"] = "circle"
    r: float = 1.0


@dataclass
class LitSquare:
    kind: Literal["square"] = "square"
    side: float = 1.0


def test_literal_tag_field_union():
    @dataclass
    class LitDrawing:
        shapes: List[Union[LitCircle, LitSquare]] = field(default_factory=list)

    drawing = LitDrawing([LitSquare(side=2.0), LitCircle(r=3.0)])
    assert roundtrip(LitDrawing, drawing) == drawing
    assert thronf.load(LitDrawing, {"shapes": [{"kind": "square"}]}).shapes == [LitSquare()]


def test_union_of_instances_prefers_own_class():
    d = thronf.load(Drawing, {"shapes": [Square(2.0)]})
    assert d.shapes == [Square(2.0)]


# ------------------------------------------------------------------------------------------
# 8. ignore_unknown_fields


def test_ignore_unknown_fields_false_raises():
    with pytest.raises(ConfigDoesNotTypecheck, match="bogus"):
        thronf.load(Outer, {"name": "a", "bogus": 1}, ignore_unknown_fields=False)
    with pytest.raises(ConfigDoesNotTypecheck, match="bogus"):
        thronf.load(
            Outer, {"name": "a", "inner": {"bogus": 1}}, ignore_unknown_fields=False
        )
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Drawing, {"main": {"bogus": 1}}, ignore_unknown_fields=False)
    # True and the default keep ignoring them
    assert thronf.load(Outer, {"name": "a", "bogus": 1}, ignore_unknown_fields=True)
    assert thronf.load(Outer, {"name": "a", "inner": {"bogus": 1}})


def test_ignore_unknown_fields_default_follows_global(monkeypatch):
    monkeypatch.setattr(ThronfigDefaultBehavior, "ignore_unknown_fields", False)
    with pytest.raises(ConfigDoesNotTypecheck):
        thronf.load(Outer, {"name": "a", "bogus": 1})
    assert thronf.load(Outer, {"name": "a", "bogus": 1}, ignore_unknown_fields=True)


@dataclass
class TSub(Thronfig):
    a: int = 0


@dataclass
class TCfg(Thronfig):
    sub: TSub = field(default_factory=TSub)
    b: int = 0


def test_thronfig_ignore_unknown_fields_false():
    with pytest.raises(ConfigDoesNotTypecheck, match="bogus"):
        TCfg.from_dict({"bogus": 1}, ignore_unknown_fields=False)
    with pytest.raises(ConfigDoesNotTypecheck, match="bogus"):
        TCfg.from_dict({"sub": {"bogus": 1}}, ignore_unknown_fields=False)
    with pytest.raises(ConfigDoesNotTypecheck, match="bogus"):
        TCfg.from_dict({}, patch_dict={"bogus": 1}, ignore_unknown_fields=False)
    with pytest.raises(ConfigDoesNotTypecheck, match="bogus"):
        TCfg.from_json_string('{"sub": {"bogus": 1}}', ignore_unknown_fields=False)
    assert TCfg.from_dict({"bogus": 1, "sub": {"bogus": 2}}) == TCfg()

    cfg = TCfg()
    cfg.sub = {"a": 1, "bogus": 2}  # type: ignore[assignment]
    with pytest.raises(ConfigDoesNotTypecheck):
        cfg.typecheck_and_convert(ignore_unknown_fields=False)


def test_thronfig_ignore_unknown_default_follows_global(monkeypatch):
    monkeypatch.setattr(ThronfigDefaultBehavior, "ignore_unknown_fields", False)
    with pytest.raises(ConfigDoesNotTypecheck):
        TCfg.from_dict({"sub": {"bogus": 1}})
    with pytest.raises(ConfigDoesNotTypecheck):
        TCfg.from_dict({"bogus": 1})


def test_thronfig_to_dict_is_json_serializable():
    @dataclass
    class Cfg(Thronfig):
        counts: Dict[int, int] = field(default_factory=dict)
        tags: Set[str] = field(default_factory=set)

    cfg = Cfg.from_dict({"counts": {"1": 2}, "tags": ["b", "a"]})
    assert cfg.counts == {1: 2} and cfg.tags == {"a", "b"}
    assert cfg.to_dict() == {"counts": {"1": 2}, "tags": ["a", "b"]}
    assert Cfg.from_json_string(cfg.to_json_string()) == cfg
