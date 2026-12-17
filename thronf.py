from typing import TypeVar, Type, Callable, Any, Union, Sequence, Tuple, Mapping
from typing import Optional, get_args, get_origin, cast, get_type_hints
from typing import Dict, TextIO, Literal, List, ForwardRef, NoReturn, Annotated
from types import MemberDescriptorType
from enum import Enum
import collections.abc as abc
from functools import partial, wraps
from dataclasses import dataclass, fields, asdict, MISSING, replace, Field, _MISSING_TYPE
from dataclasses import is_dataclass
import os
import sys
import json
import weakref
import argparse
from copy import deepcopy  # only to copy an argparser

try:
    from types import UnionType

    _uniontypes = (Union, UnionType)
except ImportError:
    _uniontypes = (Union,)

_T = TypeVar("_T")
ThronfigSubclassT = TypeVar("ThronfigSubclassT", bound="Thronfig")
ATOMIC_TYPES = (str, bool, int, float, type(None))


class _MISSING_pretty_type:
    def __repr__(self):
        return "<MISSING>"


_MISSING_pretty = _MISSING_pretty_type()

ThronfigValueT = Union[
    str,
    bool,
    int,
    float,
    type(None),
    Sequence["ThronfigValueT"],
    Mapping[str, "ThronfigValueT"],
    "Thronfig",
]
PreInitValueT = Union[
    str,
    bool,
    int,
    float,
    type(None),
    _MISSING_pretty_type,
    Sequence["PreInitValueT"],
    Mapping[str, "PreInitValueT"],
    "Thronfig",
    "_PreInitT",
]
_PreInitT = Mapping[str, PreInitValueT]
""" values of a complex object thronfig field before it is properly init'd """


class ThronfigDefaultBehavior:
    """change these values to globally override Thronfig behaviors"""

    ignore_unknown_fields: bool = True
    catch_missing_arguments_during_typecheck_not_argparse: bool = True
    allow_parsing_None_as_JSON_null: bool = True
    union_tag_key: Optional[str] = "__type__"
    """dict key naming the dataclass type of a value in a union of several dataclasses.
    Always honored on load when present; written on dump only if tagging is enabled.
    Set to None to disable tags entirely."""
    tag_unions_on_dump: bool = False
    """default for `dump(..., tag_unions=...)`"""


class InvalidConfigError(TypeError):
    """user-raised error for missing config expectations not specified in the type"""


class ConfigDoesNotTypecheck(TypeError):
    """lib-raised error for configs that fail to meet their declared types"""


class BadTypeAnnotation(ConfigDoesNotTypecheck):
    """lib-raised error for when the annotated types are malformed, or unknown"""


class ConfigArgumentPatchingError(argparse.ArgumentTypeError):
    """when argparse argpatching into Thronfigs fails"""


def _only_expected_kwargs(
    f: Callable[..., Any], kwargs_dict: Mapping[str, Any]
) -> Dict[str, Any]:
    """
    given a function f and a dict to be used like f(**kwargs_dict), filter
    the kwargs_dict to contain only valid arg names for f
    """
    return {k: kwargs_dict[k] for k in f.__code__.co_varnames if (k in kwargs_dict)}


def _all_expected_kwargs(
    f: Callable[..., Any],
    kwargs_dict: Mapping[str, Any],
    default_value: Any = MISSING,
    exclude_varnames: Sequence[str] = ("self", "cls"),
) -> Dict[str, Any]:
    """not used, but this is how you'd init a fully empty dataclass"""
    return {
        k: (kwargs_dict[k] if k in kwargs_dict else default_value)
        for k in f.__code__.co_varnames
        if (k not in exclude_varnames)
    }


def _patch_dict_inplace(
    orig_dict: Dict[str, Any],
    patch_dict: Mapping[str, Any],
) -> Dict[str, Any]:
    for patch_key, patch_val in patch_dict.items():
        if isinstance(patch_val, _MISSING_TYPE):
            continue
        patch_val_is_dict = isinstance(patch_val, Mapping)
        if (orig_val := orig_dict.get(patch_key)) is None:
            # field not found; if the patch val is a dict, make a new complex
            # field (empty dict or appropriate empty Thronfig)
            if patch_val_is_dict:
                orig_val = dict()
                orig_dict[patch_key] = orig_val
        if isinstance(orig_val, dict) and patch_val_is_dict:
            _patch_dict_inplace(orig_val, patch_val)
        else:
            orig_dict[patch_key] = patch_val
    return orig_dict


def _open_fname_or_file(
    fname_or_file: Union[str, os.PathLike, TextIO, None],
    open_mode: Literal["r", "w"],
    treat_hyphen_path_as_stdin: bool = False,
):
    # the return of this goes straight into a with statement, which can't handle None, so we
    # just raise a FileNotFoundError hoping that whatever is catching exceptions from this
    # function will also catch FileNotFoundError
    if fname_or_file is None:
        raise FileNotFoundError(f"cannot open fname or file given fname_or_file=None")
    if (
        treat_hyphen_path_as_stdin
        and isinstance(fname_or_file, (str, os.PathLike))
        and fname_or_file == "-"
    ):
        fname_or_file = sys.stdin
        assert fname_or_file is not None

    return (
        open(fname_or_file, open_mode)
        if isinstance(fname_or_file, (str, os.PathLike))
        else fname_or_file
    )


class _ThronfigArgparseAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        """namespace will only contain one item: the patch_dict"""
        assert option_string is not None
        return _ThronfigArgparseAction.read_in_option_strings(
            namespace, values, option_string
        )

    @staticmethod
    def read_in_option_strings(namespace: argparse.Namespace, values, option_string: str):
        """patches namespace._patch_dict field specified by option_string with values"""
        assert option_string.startswith("--")
        accesses = option_string[2:].split(".")
        #  e.g. "--main.io.load_fname 'asdf.txt'" gives accesses = ["main", "io", "load_fname"]

        assert isinstance(namespace._patch_dict, dict)
        curr_parent_of_key_to_patch = namespace._patch_dict
        n_accesses = len(accesses)
        for i, access in enumerate(accesses):
            is_last_access = i == n_accesses - 1
            if access not in curr_parent_of_key_to_patch:
                curr_parent_of_key_to_patch[access] = None if is_last_access else dict()
            child_value = curr_parent_of_key_to_patch[access]
            if isinstance(child_value, dict):
                curr_parent_of_key_to_patch = child_value
                # continue down the stack of dict accesses
                continue
            else:
                # if we reached an atomic value and it is also the last access in the stack
                # of accesses then modify the value in the patch_dict
                if i == n_accesses - 1:
                    curr_parent_of_key_to_patch[access] = values
                    break
                else:
                    # not the final access, but the parent is not a dict
                    raise ConfigArgumentPatchingError(
                        f"patching argument {option_string} failed: parent field {repr(access)} is not a dict/complex Thronfig"
                    )

            # if none of the branches above terminated or continued the loop,
            raise ConfigArgumentPatchingError(
                f"patching argument {option_string} is not an atomic value that can be patched from the command line"
            )


class _ArgTypeReader:
    def __init__(self, fieldtype: Type):
        if fieldtype is str:
            self.reader = str
        else:
            self.reader = json.loads
        self.fieldtype = fieldtype

    def __call__(self, s: str):
        if ThronfigDefaultBehavior.allow_parsing_None_as_JSON_null:
            if self.fieldtype is not str and s == "None":
                s = "null"
        try:
            return self.reader(s)
        except json.JSONDecodeError as e:
            if not s:
                # empty string fails the decoder, but for us returning None is fine
                return None
            # return the string, hope that any error will be caught at typecheck instead
            if s[0] == "[" and s[-1] == "]":
                # special handling for strings inside JSON arrays: since the shell might eat
                # the double quotes around strings. For instance, --arg ["foo","bar"] leaves
                # the string to pass to json.loads to be the invalid '[foo,bar]' rather than
                # '["foo","bar"]'. Warn the user to try wrapping the array in verbatim quotes ''
                raise argparse.ArgumentTypeError(
                    f'could not parse as JSON array: {repr(s)}. Maybe your shell has eaten the string quotes from the string items in the array; try wrapping the array in verbatim quotes like \'["a","b"]\' or escape the quotes like \\[\\"a\\",\\"b\\"\\].\nThe JSON decoder gave this error:\n{e.args}'
                ) from e
            return s
        except BaseException as e:
            print(
                f"uncaught argument parsing error on string {repr(s)}: {e}, (intended type {self.fieldtype})",
                file=sys.stderr,
            )
            raise e


class _ArgTupleTypesReader:
    def __init__(self, tuple_types: Sequence[Type]):
        assert Ellipsis not in tuple_types, "Tuple[T,...] should be treated as Sequence!!"
        self.n_items_read = 0
        self.readers = tuple(_ArgTypeReader(ty) for ty in tuple_types)

    def __call__(self, s: str):
        ret = self.readers[self.n_items_read](s)
        self.n_items_read += 1
        return ret


def _parse_args_mine(
    parser: argparse.ArgumentParser,
    args: Optional[Sequence[str]],
    expect_all_args_to_be_known: bool,
) -> Tuple[argparse.Namespace, Sequence[str]]:
    init_namespace = argparse.Namespace(_patch_dict=dict())
    if expect_all_args_to_be_known:
        namespace = parser.parse_args(args, namespace=init_namespace)
        remains = []
    else:
        namespace, remains = parser.parse_known_args(args, namespace=init_namespace)
    return namespace, remains


def resolve_type(
    ty: Union[Type, ForwardRef],
    *,
    globals: Optional[dict] = None,
    locals: Optional[dict] = None,
) -> Type:
    __A = type("__A", (object,), {"__annotations__": {"a": ty}})
    ty_ = get_type_hints(__A, globalns=globals, localns=locals)["a"]
    return ty_


def _format_typename(ty: Union[Type, ForwardRef]) -> str:
    if get_origin(ty) is not None:
        return repr(ty)
    elif isinstance(ty, ForwardRef):
        return ty.__forward_arg__
    else:
        return ty.__qualname__


# ------------------------------------------------------------------------------------------
# type annotation resolution


def _resolve_type_with_extras(
    ty: Union[Type, ForwardRef, str], globals: Optional[dict], locals: Optional[dict]
) -> Any:
    __A = type("__A", (object,), {"__annotations__": {"a": ty}})
    return get_type_hints(__A, globalns=globals, localns=locals, include_extras=True)["a"]


def _is_type_alias(ty: Any) -> bool:
    """PEP 695 `type X = ...` aliases (typing.TypeAliasType), e.g. numpy 2's NDArray"""
    return type(ty).__name__ == "TypeAliasType" and hasattr(ty, "__value__")


def _unwrap_type(ty: Any) -> Any:
    """
    strips Annotated[T, ...], NewType and PEP 695 type alias wrappers down to the underlying
    type, e.g. numpy's NDArray[np.float64] to np.ndarray[..., np.dtype[np.float64]]
    """
    while True:
        origin = get_origin(ty)
        if origin is Annotated:
            ty = get_args(ty)[0]
        elif _is_type_alias(ty):
            ty = ty.__value__
        elif _is_type_alias(origin):
            value = origin.__value__
            try:
                ty = (
                    value[get_args(ty)] if getattr(origin, "__type_params__", ()) else value
                )
            except TypeError:
                ty = value
        elif (supertype := getattr(ty, "__supertype__", None)) is not None:  # NewType
            ty = supertype
        else:
            return ty


def _is_dataclass_type(ty: Any) -> bool:
    return isinstance(ty, type) and is_dataclass(ty)


def _is_dataclass_instance(value: Any) -> bool:
    return is_dataclass(value) and not isinstance(value, type)


_field_types_cache: "weakref.WeakKeyDictionary[type, Dict[str, Any]]" = (
    weakref.WeakKeyDictionary()
)


def _field_types(cls: type) -> Dict[str, Any]:
    """
    Resolved types of the dataclass fields of `cls`. String annotations (e.g. from
    `from __future__ import annotations`) are evaluated in the namespace of the module
    defining the class, via typing.get_type_hints. Results are cached per class.
    """
    cached = _field_types_cache.get(cls)
    if cached is not None:
        return cached
    try:
        hints = get_type_hints(cls, include_extras=True)
    except Exception as err:
        hints = {f.name: _resolve_field_type_fallback(cls, f, err) for f in fields(cls)}
    result = {f.name: hints.get(f.name, f.type) for f in fields(cls)}
    _field_types_cache[cls] = result
    return result


def _resolve_field_type_fallback(cls: type, fieldspec: Field, err: Exception) -> Any:
    """
    get_type_hints fails as a whole if any one annotation fails to evaluate. Retry field by
    field, in the namespaces of each class in the MRO, then in thronf's own namespace (which
    is how older thronf versions resolved string annotations).
    """
    ty = fieldspec.type
    if not isinstance(ty, (str, ForwardRef)):
        return ty
    namespaces: List[Tuple[Optional[dict], Optional[dict]]] = []
    for klass in cls.__mro__:
        if klass is object:
            continue
        module = sys.modules.get(klass.__module__)
        namespaces.append((dict(vars(module)) if module else {}, dict(vars(klass))))
    namespaces.append((globals(), None))
    last_err: BaseException = err
    for globalns, localns in namespaces:
        try:
            return _resolve_type_with_extras(ty, globalns, localns)
        except Exception as e:
            last_err = e
    note = ""
    if sys.version_info < (3, 10) and "|" in str(ty):
        note = (
            " (note: `X | Y` union syntax in string annotations can only be evaluated on"
            " python >= 3.10; use Optional[...] / Union[...] instead)"
        )
    raise BadTypeAnnotation(
        f"could not resolve the type annotation {ty!r} of field "
        f"{cls.__qualname__}.{fieldspec.name}: {last_err!r}{note}"
    ) from last_err


# ------------------------------------------------------------------------------------------
# custom type hooks


@dataclass(frozen=True)
class _TypeHook:
    dump: Callable[..., Any]
    load: Callable[..., Any]
    pass_type: bool


_type_hooks: Dict[type, _TypeHook] = {}


def register_type(
    tp: Any,
    *,
    dump: Callable[..., Any],
    load: Callable[..., Any],
    pass_type: bool = False,
) -> None:
    """
    Register how values of a custom (non-dataclass, non-JSON) type are dumped and loaded.

    - `tp`: the class, or a parametrized generic of it; hooks are keyed by
      `typing.get_origin(tp) or tp`, so registering `np.ndarray` also covers fields
      annotated `NDArray[np.float64]`. Subclasses of `tp` are matched too.
    - `dump(value)`: returns a JSON-able value (it is dumped further if needed).
    - `load(data)`: builds the custom value from the JSON-able data; raise any exception to
      reject the data (e.g. so another branch of a Union is tried).
    - `pass_type`: if True, the hooks are called as `dump(value, declared_type)` and
      `load(data, declared_type)`, e.g. to read the dtype out of `NDArray[np.float64]`.
      If False, values that already are instances of `tp` skip the load hook.
    """
    tp = _unwrap_type(tp)
    key = get_origin(tp) or tp
    if not isinstance(key, type):
        raise TypeError(f"register_type expects a class or generic alias, got {tp!r}")
    _type_hooks[key] = _TypeHook(dump=dump, load=load, pass_type=pass_type)


def unregister_type(tp: Any) -> None:
    """remove the hooks registered with `register_type` for `tp`, if any"""
    tp = _unwrap_type(tp)
    _type_hooks.pop(get_origin(tp) or tp, None)


def _hook_for_class(klass: Any) -> Optional[Tuple[type, _TypeHook]]:
    if not _type_hooks or not isinstance(klass, type):
        return None
    for k in klass.__mro__:
        hook = _type_hooks.get(k)
        if hook is not None:
            return k, hook
    return None


def register_numpy() -> None:
    """
    Register hooks for numpy arrays (dumped with `.tolist()`, loaded with `np.asarray`,
    using the dtype from annotations like `NDArray[np.float64]` when present) and numpy
    scalars. Imports numpy lazily; numpy is not a dependency of thronf.
    """
    import numpy as np  # pyright: ignore[reportMissingImports]

    def _dtype_from_annotation(tp: Any) -> Any:
        # NDArray[np.float64] is np.ndarray[Any, np.dtype[np.float64]] (shape, dtype)
        args = get_args(tp)
        if len(args) == 2:
            dargs = get_args(args[1])
            if (
                len(dargs) == 1
                and isinstance(dargs[0], type)
                and issubclass(dargs[0], np.generic)
            ):
                return dargs[0]
        return None

    def load_array(data: Any, tp: Any) -> Any:
        if not isinstance(data, (list, tuple, np.ndarray, int, float, np.generic)):
            raise TypeError(f"cannot make an array from a {type(data).__qualname__}")
        dtype = _dtype_from_annotation(tp)
        arr = np.asarray(data, dtype=dtype)
        if dtype is None and arr.dtype == object:
            raise TypeError("data is ragged or not numeric")
        return arr

    def load_scalar(data: Any, tp: Any) -> Any:
        if not isinstance(data, (bool, int, float, np.generic)):
            raise TypeError(f"cannot make a numpy scalar from a {type(data).__qualname__}")
        if isinstance(tp, type) and issubclass(tp, np.generic) and tp is not np.generic:
            return tp(data)
        return np.asarray(data)[()]

    register_type(
        np.ndarray, dump=lambda a, tp: a.tolist(), load=load_array, pass_type=True
    )
    register_type(np.generic, dump=lambda x, tp: x.item(), load=load_scalar, pass_type=True)


# ------------------------------------------------------------------------------------------
# loading (typecheck + convert)


def _resolve_ignore_unknown_fields(
    ignore_unknown_fields: Union[bool, Literal["default"]],
) -> bool:
    if ignore_unknown_fields == "default":
        return ThronfigDefaultBehavior.ignore_unknown_fields
    return bool(ignore_unknown_fields)


def _parse_mapping_key(keytype: type, key: Any) -> Tuple[bool, Any]:
    """parse dict keys of non-str key types; JSON object keys are always strings"""
    if keytype is bool:
        if isinstance(key, bool):
            return True, key
        if key in ("true", "True"):
            return True, True
        if key in ("false", "False"):
            return True, False
        return False, None
    if keytype is int:
        if isinstance(key, int) and not isinstance(key, bool):
            return True, key
        if isinstance(key, str):
            try:
                return True, int(key)
            except ValueError:
                return False, None
        return False, None
    if keytype is float:
        if isinstance(key, (int, float)) and not isinstance(key, bool):
            return True, float(key)
        if isinstance(key, str):
            try:
                return True, float(key)
            except ValueError:
                return False, None
        return False, None
    raise AssertionError(f"unsupported key type {keytype}")


_SEQUENCE_ORIGINS = (abc.Sequence, list, abc.MutableSequence)
_SET_ORIGINS = (set, frozenset, abc.Set, abc.MutableSet)
_MAPPING_ORIGINS = (dict, abc.Mapping, abc.MutableMapping)


def _indent(n: int, s: str) -> str:
    return "\n".join(map(lambda line: " " * n + line, s.split("\n")))


class _Loader:
    """typechecks a value against a declared type, converting it along the way"""

    def __init__(self, root_name: str, ignore_unknown_fields: bool):
        self.root_name = root_name
        self.ignore_unknown_fields = ignore_unknown_fields

    def go(
        self,
        name: str,
        seq_indices: Tuple[int, ...],
        expected_type: Any,
        value: Any,
        union_nest_level: int,
        is_directly_union_branch: bool,
    ) -> Any:
        # seq_indices is the index of the value if it's nested in some sequence parent value
        formatted_seq_inds = "".join(("[{}]".format(i)) for i in seq_indices)

        def fail(badvalue: str = "", badtype: str = "") -> NoReturn:
            if isinstance(value, Thronfig):
                for fieldspec in fields(value):
                    if isinstance(getattr(value, fieldspec.name), _MISSING_TYPE):
                        object.__setattr__(value, fieldspec.name, _MISSING_pretty)
            elif isinstance(value, dict):
                for k, v in value.items():
                    if isinstance(v, _MISSING_TYPE):
                        value[k] = _MISSING_pretty
            error_type = BadTypeAnnotation if badtype else ConfigDoesNotTypecheck
            raise error_type(
                f"""
  - {self.root_name}{name}{formatted_seq_inds} {"expects a value of type" if not is_directly_union_branch else "can be of type"}
        {_format_typename(expected_type)}"""
                + (
                    (
                        f"""
    but got value
        {repr(value)}
    which {badvalue}"""
                    )
                    if not badtype
                    else f"""
    which is not a valid type as it {badtype}"""
                )
            )

        def assert_(cond: Any, badvalue: str = "", badtype: str = ""):
            if not cond:
                fail(badvalue, badtype)

        if isinstance(expected_type, (str, ForwardRef)):
            # bare string types can only come from user-built types, e.g. load(list["X"]);
            # field annotations are already resolved in their own module by _field_types
            expected_type = _resolve_type_with_extras(expected_type, globals(), None)
        expected_type = _unwrap_type(expected_type)
        if expected_type is Any or isinstance(expected_type, TypeVar):
            return value

        origin = get_origin(expected_type)
        argtypes = get_args(expected_type)

        hooked = _hook_for_class(origin or expected_type)
        if hooked is not None:
            hook_cls, hook = hooked
            assert_(value is not None, f"is None, not a {hook_cls.__qualname__}")
            if not hook.pass_type and isinstance(value, hook_cls):
                return value
            try:
                if hook.pass_type:
                    return hook.load(value, expected_type)
                return hook.load(value)
            except Exception as e:
                fail(
                    f"could not be loaded by the hook registered for {hook_cls.__qualname__}: {e!r}"
                )

        if origin is tuple:
            assert_(
                isinstance(value, Sequence) and not isinstance(value, str),
                "is not a tuple",
            )
            value = cast(Sequence, value)
            if Ellipsis in argtypes:
                assert_(
                    len(argtypes) == 2 and argtypes[0] is not Ellipsis,
                    badtype="has ... in it but not in the only correct form Tuple[T,...]",
                )
                argtypes = tuple(argtypes[0] for _ in value)
            assert_(
                len(value) == len(argtypes),
                f"does not have the same number of elements as there are types in {expected_type}",
            )
            return tuple(
                self.go(name, seq_indices + (i,), argtype, elem, union_nest_level, False)
                for i, (argtype, elem) in enumerate(zip(argtypes, value))
            )
        elif origin in _SEQUENCE_ORIGINS:
            assert_(len(argtypes) <= 1, badtype="has more than one type parameter")
            assert_(
                isinstance(value, Sequence) and not isinstance(value, str),
                "is not a sequence",
            )
            value = cast(Sequence, value)
            elemtype = argtypes[0] if argtypes else Any
            items = [
                self.go(name, seq_indices + (i,), elemtype, elem, union_nest_level, False)
                for i, elem in enumerate(value)
            ]
            # Sequence[T] gives tuples (immutable), as it always has; list[T] gives lists
            return tuple(items) if origin is abc.Sequence else items
        elif origin in _SET_ORIGINS:
            assert_(len(argtypes) <= 1, badtype="has more than one type parameter")
            assert_(
                isinstance(value, (list, tuple, set, frozenset)),
                "is not a set, or a list of set elements",
            )
            value = cast(Sequence, value)
            elemtype = argtypes[0] if argtypes else Any
            items = [
                self.go(name, seq_indices + (i,), elemtype, elem, union_nest_level, False)
                for i, elem in enumerate(value)
            ]
            try:
                return set(items) if origin in (set, abc.MutableSet) else frozenset(items)
            except TypeError as e:
                fail(f"has elements that cannot be put in a set: {e}")
        elif origin in _uniontypes:
            if value is None and type(None) in argtypes:
                return None
            candidates = self._union_candidates(argtypes, value, assert_)
            typecheck_errs: List[ConfigDoesNotTypecheck] = []
            for argtype in candidates:
                try:
                    return self.go(
                        name, seq_indices, argtype, value, union_nest_level + 1, True
                    )
                except ConfigDoesNotTypecheck as typecheck_err:
                    typecheck_errs.append(typecheck_err)
                    continue
            # still here means all Union types have failed to match
            # gather up all the typecheck errors in a big report
            all_reports = "".join(
                map(
                    partial(_indent, 2 * (union_nest_level + 1)),
                    (",".join(err.args) for err in typecheck_errs),
                )
            )
            fail(
                "was not of any of the types in the Union, with the following errors when trying each possible type:\n  "
                + all_reports,
            )
        elif origin is Literal:
            assert_(
                (valtype := type(value)) in ATOMIC_TYPES,
                f"is of type {valtype} which cannot be matched with primitive values in type {expected_type}",
            )
            # values in origin should all be primitive hashable types so we can just return them as is
            assert_(value in argtypes, f"is not one of the choices in {expected_type}")
            return value
        elif origin in _MAPPING_ORIGINS:
            # origin is only non-None for typing.Dict/Mapping or for types with type
            # arguments, like dict[k] (which will get caught by this assert), or dict[k,v].
            # if the type is just dict (origin None) or a bare typing.Dict/Mapping, only the
            # container type is checked.
            if not argtypes:
                assert_(isinstance(value, Mapping), "is not a dict or Mapping")
                return value
            assert_(
                len(argtypes) == 2,
                badtype="must have a key and value type specified, e.g. dict[str, YourValueType]",
            )
            kt, vt = argtypes
            kt = _unwrap_type(kt)
            key_is_str = isinstance(kt, type) and issubclass(kt, str)
            assert_(
                key_is_str or kt in (int, float, bool),
                badtype="specifies a key type that is not str, int, float or bool",
            )
            assert_(isinstance(value, Mapping), "is not a dict or Mapping")
            mapping = cast(Mapping, value)
            if key_is_str:
                assert_(
                    all(map(lambda k: isinstance(k, str), mapping.keys())),
                    "has keys that are not strings",
                )
            new_mapping: Dict[Any, Any] = {}
            for key in mapping:
                if key_is_str:
                    parsed_key = key
                else:
                    ok, parsed_key = _parse_mapping_key(kt, key)
                    assert_(ok, f"has key {key!r} that is not a valid {kt.__qualname__}")
                new_mapping[parsed_key] = self.go(
                    name + formatted_seq_inds + f'["{key}"]',
                    (),
                    vt,
                    mapping[key],
                    union_nest_level,
                    False,
                )
            return new_mapping
        elif origin is None:
            # class type, no origin
            if _is_dataclass_type(expected_type):
                return self._load_dataclass(
                    name + formatted_seq_inds, expected_type, value, union_nest_level, fail
                )
            if isinstance(expected_type, type) and issubclass(expected_type, Enum):
                if isinstance(value, expected_type):
                    return value
                try:
                    return expected_type(value)
                except (ValueError, TypeError):
                    fail(f"is not a value of the enum {_format_typename(expected_type)}")
            # allow one type of value cast: if the expected type is float and the
            # value is an int (... or bool, but such is python and its funny bools)
            if expected_type is float and isinstance(value, int):
                return float(value)
            assert_(
                isinstance(expected_type, type),
                badtype="is not a class or a supported typing construct",
            )
            assert_(
                isinstance(value, expected_type),
                f"is not a primitive value of type {_format_typename(expected_type)}",
            )
            return value
        else:
            raise ValueError(
                f"during typechecking, encountered unknown origin {origin} of type {expected_type}"
            )

    def _union_candidates(
        self,
        argtypes: Tuple[Any, ...],
        value: Any,
        assert_: Callable[..., None],
    ) -> Sequence[Any]:
        """
        Branches of a Union to try, in order. Without dataclass tags this is every branch
        in declared order ("first branch that typechecks"). Dicts carrying a union tag key
        only try the dataclass named by the tag; dataclass instances try their own class
        first.
        """
        dc_members = [a for a in argtypes if _is_dataclass_type(_unwrap_type(a))]
        if not dc_members:
            return argtypes
        tag_key = ThronfigDefaultBehavior.union_tag_key
        if (
            tag_key
            and isinstance(value, Mapping)
            and tag_key in value
            and not any(_declares_field(_unwrap_type(m), tag_key) for m in dc_members)
        ):
            tag = value[tag_key]
            named = [m for m in dc_members if _dataclass_tag_matches(_unwrap_type(m), tag)]
            assert_(
                len(named) <= 1,
                badtype=f"has more than one dataclass type named {tag!r}, so the union tag {tag_key!r} is ambiguous",
            )
            assert_(
                len(named) == 1,
                f"has union tag {tag_key!r}: {tag!r}, which names none of the dataclass types in the Union",
            )
            return named
        if _is_dataclass_instance(value):
            own = [m for m in dc_members if isinstance(value, _unwrap_type(m))]
            return own + [a for a in argtypes if a not in own]
        return argtypes

    def _load_dataclass(
        self,
        name: str,
        cls: type,
        value: Any,
        union_nest_level: int,
        fail: Callable[..., NoReturn],
    ) -> Any:
        if not (isinstance(value, Mapping) or _is_dataclass_instance(value)):
            fail("is not a dict-like mapping or dataclass instance")
        dict_: Dict[str, Any] = (
            dict(value)
            if isinstance(value, Mapping)
            else {f.name: getattr(value, f.name) for f in fields(value)}
        )
        cls_fields = fields(cls)
        known_names = {f.name for f in cls_fields}

        tag_key = ThronfigDefaultBehavior.union_tag_key
        if tag_key and tag_key not in known_names:
            # union tags are only checked when choosing a Union branch; elsewhere they are
            # dropped (and never count as unknown fields)
            dict_.pop(tag_key, None)

        unknown = [k for k in dict_ if k not in known_names]
        if unknown:
            if not self.ignore_unknown_fields:
                fail(
                    f"has field(s) {unknown} not declared in {_format_typename(cls)} (and ignore_unknown_fields is False)"
                )
            for k in unknown:
                del dict_[k]

        is_thronfig = issubclass(cls, Thronfig)
        if is_thronfig:
            # Thronfigs fill in missing fields from their default dict, merging into
            # nested defaults (plain dataclasses let their own constructor fill defaults)
            dict_ = _patch_dict_inplace(
                cast(Type[Thronfig], cls).make_default_dict(), dict_
            )

        fieldtypes = _field_types(cls)
        kwargs: Dict[str, Any] = {}
        for fieldspec in cls_fields:
            fieldname = fieldspec.name
            if not fieldspec.init:
                continue
            if fieldname in dict_:
                if isinstance(dict_[fieldname], (_MISSING_TYPE, _MISSING_pretty_type)):
                    fail(
                        f"has no specified value for field '{fieldname}' but the {_format_typename(cls)} field '{fieldname}' had no default declared either"
                    )
                kwargs[fieldname] = self.go(
                    name + "." + fieldname,
                    (),
                    fieldtypes[fieldname],
                    dict_[fieldname],
                    union_nest_level,
                    False,
                )
            elif isinstance(fieldspec.default, _MISSING_TYPE) and isinstance(
                fieldspec.default_factory, _MISSING_TYPE
            ):
                fail(
                    f"has no specified value for field '{fieldname}' but the {_format_typename(cls)} field '{fieldname}' had no default declared either"
                )
        obj = cls(**kwargs)
        # this is a typechecked and converted dataclass, run __post_typecheck__
        post_typecheck = getattr(obj, "__post_typecheck__", None)
        if callable(post_typecheck):
            post_typecheck()
        return obj


def _declares_field(cls: Any, name: str) -> bool:
    return _is_dataclass_type(cls) and any(f.name == name for f in fields(cls))


def _dataclass_tag_matches(cls: type, tag: Any) -> bool:
    return tag == cls.__name__ or tag == cls.__qualname__


# ------------------------------------------------------------------------------------------
# dumping


def _runtime_matches(ty: Any, value: Any) -> bool:
    """cheap check used to pick which Union branch a value should be dumped as"""
    ty = _unwrap_type(ty)
    if ty is Any:
        return True
    origin = get_origin(ty)
    if origin is Literal:
        return any(value == a and type(value) is type(a) for a in get_args(ty))
    if origin in _uniontypes:
        return any(_runtime_matches(a, value) for a in get_args(ty))
    klass = origin or ty
    return isinstance(klass, type) and isinstance(value, klass)


class _Dumper:
    """walks values using declared types and type hooks, producing JSON-able values"""

    def __init__(self, tag_unions: bool):
        self.tag_unions = tag_unions
        self.tag_key = ThronfigDefaultBehavior.union_tag_key

    def go(self, ty: Any, value: Any) -> Any:
        if type(value) in ATOMIC_TYPES:
            return value
        if isinstance(ty, (str, ForwardRef)):
            try:
                ty = _resolve_type_with_extras(ty, globals(), None)
            except Exception:
                ty = Any
        ty = _unwrap_type(ty)

        hooked = _hook_for_class(type(value))
        if hooked is not None:
            hook_cls, hook = hooked
            if hook.pass_type:
                declared_hook = _hook_for_class(get_origin(ty) or ty)
                out = hook.dump(value, ty if declared_hook == hooked else type(value))
            else:
                out = hook.dump(value)
            if isinstance(out, hook_cls):
                return out
            return self.go(Any, out)

        origin = get_origin(ty)
        args = get_args(ty)
        if origin in _uniontypes:
            return self._union(args, value)
        if _is_dataclass_instance(value):
            return self._dataclass(value)
        if isinstance(value, Enum):
            return self.go(Any, value.value)
        if isinstance(value, Mapping):
            vt = args[1] if origin in _MAPPING_ORIGINS and len(args) == 2 else Any
            return {self._key(k): self.go(vt, v) for k, v in value.items()}
        if isinstance(value, tuple):
            if (
                origin is tuple
                and args
                and Ellipsis not in args
                and len(args) == len(value)
            ):
                types: Sequence[Any] = args
            elif origin in (tuple,) + _SEQUENCE_ORIGINS and args:
                types = (args[0],) * len(value)
            else:
                types = (Any,) * len(value)
            return tuple(self.go(t, v) for t, v in zip(types, value))
        if isinstance(value, (list, set, frozenset, abc.Sequence)) and not isinstance(
            value, (str, bytes, bytearray)
        ):
            et = (
                args[0]
                if origin in _SEQUENCE_ORIGINS + _SET_ORIGINS and len(args) == 1
                else Any
            )
            items = [self.go(et, v) for v in value]
            if isinstance(value, (set, frozenset)):
                try:  # deterministic output, so dumped files diff cleanly
                    items = sorted(items)
                except TypeError:
                    pass
            return items
        return value

    def _union(self, args: Tuple[Any, ...], value: Any) -> Any:
        if value is None:
            return None
        if _is_dataclass_instance(value):
            dumped = self._dataclass(value)
            if self.tag_unions and self.tag_key and self.tag_key not in dumped:
                dc_members = [a for a in args if _is_dataclass_type(_unwrap_type(a))]
                if len(dc_members) >= 2 and any(
                    isinstance(value, _unwrap_type(m)) for m in dc_members
                ):
                    return {self.tag_key: type(value).__name__, **dumped}
            return dumped
        for argtype in args:
            if _runtime_matches(argtype, value):
                return self.go(argtype, value)
        return self.go(Any, value)

    def _dataclass(self, value: Any) -> Dict[str, Any]:
        try:
            fieldtypes = _field_types(type(value))
        except BadTypeAnnotation:
            fieldtypes = {}
        return {
            f.name: self.go(fieldtypes.get(f.name, Any), getattr(value, f.name))
            for f in fields(value)
        }

    def _key(self, key: Any) -> Any:
        if isinstance(key, str):
            return key
        hooked = _hook_for_class(type(key))
        if hooked is not None:
            hook_cls, hook = hooked
            key = hook.dump(key, type(key)) if hook.pass_type else hook.dump(key)
        if isinstance(key, Enum):
            key = key.value
        if isinstance(key, bool):
            return "true" if key else "false"
        if isinstance(key, int):
            return int.__repr__(key)
        if isinstance(key, float):
            return float.__repr__(key)
        return key


# ------------------------------------------------------------------------------------------
# public functions for any dataclass (no need to subclass Thronfig)


def load(
    cls: Type[_T],
    data: Any,
    *,
    ignore_unknown_fields: Union[bool, Literal["default"]] = "default",
) -> _T:
    """
    Typecheck `data` (usually a dict loaded from JSON) against the type `cls` (usually a
    dataclass, which need not subclass Thronfig) and convert it into an instance. Nested
    dicts become nested dataclasses; missing fields get their declared defaults.

    - `ignore_unknown_fields`: if True, silently ignore dict keys that are not fields of
      the dataclass(es). If False, raise ConfigDoesNotTypecheck on them. If 'default', use
      `ThronfigDefaultBehavior.ignore_unknown_fields`.

    Raises ConfigDoesNotTypecheck (a TypeError) if `data` does not match the declared types.
    """
    loader = _Loader(
        _format_typename(cls), _resolve_ignore_unknown_fields(ignore_unknown_fields)
    )
    return loader.go("", (), cls, data, 0, False)


def loads(
    cls: Type[_T],
    s: Union[str, bytes],
    *,
    ignore_unknown_fields: Union[bool, Literal["default"]] = "default",
) -> _T:
    """like `load`, but parses the JSON string `s` first"""
    return load(cls, json.loads(s), ignore_unknown_fields=ignore_unknown_fields)


def dump(
    obj: Any,
    tp: Any = None,
    *,
    tag_unions: Union[bool, Literal["default"]] = "default",
) -> Any:
    """
    Convert `obj` (usually a dataclass instance) into JSON-able values: dataclasses become
    dicts, sets become (sorted) lists, dict keys of type int/float/bool become strings,
    enums become their values, and registered custom types go through their dump hooks.
    Field values are walked using the declared field types. Tuples stay tuples.

    - `tp`: the declared type of `obj`; defaults to `type(obj)`.
    - `tag_unions`: if True, dataclass values in a Union of several dataclass types get a
      `ThronfigDefaultBehavior.union_tag_key` entry naming their class, so they load back
      unambiguously. If 'default', use `ThronfigDefaultBehavior.tag_unions_on_dump`.
    """
    if tag_unions == "default":
        tag_unions = ThronfigDefaultBehavior.tag_unions_on_dump
    return _Dumper(bool(tag_unions)).go(type(obj) if tp is None else tp, obj)


def dumps(
    obj: Any,
    tp: Any = None,
    *,
    tag_unions: Union[bool, Literal["default"]] = "default",
    **json_kwargs: Any,
) -> str:
    """like `dump`, then `json.dumps(..., **json_kwargs)` (e.g. indent=2)"""
    return json.dumps(dump(obj, tp, tag_unions=tag_unions), **json_kwargs)


def _get_default_field_value(
    cls: type, fieldspec: Field, value_for_nodefaults: Any = MISSING
) -> Any:
    if not isinstance(
        (val := getattr(cls, fieldspec.name, MISSING)),
        (_MISSING_TYPE, MemberDescriptorType),
    ):
        return val
    if not isinstance((val := fieldspec.default), _MISSING_TYPE):
        return val
    if not isinstance((val := fieldspec.default_factory), _MISSING_TYPE):
        return val()
    return value_for_nodefaults


@dataclass
class Thronfig:
    def __replace_shallow(self: ThronfigSubclassT, other: ThronfigSubclassT):
        for fieldspec in fields(self):
            object.__setattr__(self, fieldspec.name, getattr(other, fieldspec.name))
        # no need to typecheck, since 'other' would have already been typechecked when it
        # was created (via from_dict)

    def __post_typecheck__(self):
        # to be overridden by superclasses, and to be run recursively (from bottom up)
        pass

    @classmethod
    def __get_default_field_value(
        cls, fieldspec: Field, value_for_nodefaults: Any = MISSING
    ) -> Union[ThronfigValueT, Any]:
        return _get_default_field_value(cls, fieldspec, value_for_nodefaults)

    @classmethod
    def make_default_dict(
        cls: Type[ThronfigSubclassT],
        value_for_nodefaults: Any = MISSING,
    ) -> Dict[str, Any]:
        def go(_cl: Type[Thronfig], override_dict: Union[Dict[str, Any], Any] = None):
            ret = {}
            for fieldspec in fields(_cl):
                fieldname = fieldspec.name
                override = (
                    override_dict.get(fieldname, value_for_nodefaults)
                    if isinstance(override_dict, dict)
                    else value_for_nodefaults
                )
                classval = _cl.__get_default_field_value(fieldspec, override)
                if isinstance(classval, Thronfig):
                    # because classval's default_factory may already populate some deeper
                    # Thronfig-typed fields with a default, we will use classval itself as an
                    # override onto classval.__class__'s default dict
                    classval = go(classval.__class__, asdict(classval))
                ret[fieldname] = classval
            return ret

        return go(cls)

    @classmethod
    def make_default(
        cls: Type[ThronfigSubclassT], value_for_nodefaults: Any = MISSING
    ) -> ThronfigSubclassT:
        return cls.from_dict(cls.make_default_dict(value_for_nodefaults))

    @classmethod
    def from_dict(
        cls: Type[ThronfigSubclassT],
        dictionary: _PreInitT,
        patch_dict: Optional[_PreInitT] = None,
        ignore_unknown_fields: Union[bool, Literal["default"]] = "default",
    ) -> ThronfigSubclassT:
        """
        - dictionary: some Mapping-like object to convert into a Thronfig dataclass. Does
          not have to contain all fields required by the dataclass if there are defaults;
          this automatically fills missing keys with dataclass-declared defaults
        - patch_dict: (Optional) another Mapping-like whose fields will override the
          corresponding fields in `dictionary`
        - ignore_unknown_fields: if True, will silently ignore field names not declared in
          the Thronfig dataclass declaration(s). If False, will throw on unknown field
          names. If 'default', will use `ThronfigDefaultBehavior.ignore_unknown_fields`
        """
        ignore_unknown_fields = _resolve_ignore_unknown_fields(ignore_unknown_fields)
        default_dict = cls.make_default_dict()
        # slap the input dict onto the default dict
        dict_to_convert = dict(
            _only_expected_kwargs(cls.__init__, dictionary)
            if ignore_unknown_fields
            else dictionary
        )
        dict_to_convert = _patch_dict_inplace(default_dict, dict_to_convert)
        # then apply the patch dict too, if specified
        if patch_dict is not None:
            dict_to_convert = _patch_dict_inplace(dict_to_convert, patch_dict)
        if not ignore_unknown_fields:
            known_names = {f.name for f in fields(cls)}
            if unknown := [k for k in dict_to_convert if k not in known_names]:
                raise ConfigDoesNotTypecheck(
                    f"\n  - {cls.__qualname__} got field(s) {unknown} not declared in"
                    f" {cls.__qualname__} (and ignore_unknown_fields is False)"
                )

        # this and typecheck_and_convert are the only places in this module
        # where we init cls using its constructor (everything else will call
        # this from_dict classmethod here)
        thronfig = cls(**_all_expected_kwargs(cls.__init__, dict_to_convert))

        # then we can typecheck
        thronfig.typecheck_and_convert(ignore_unknown_fields=ignore_unknown_fields)
        return thronfig

    @classmethod
    def from_json_string(
        cls: Type[ThronfigSubclassT],
        json_string: str,
        ignore_unknown_fields: Union[bool, Literal["default"]] = "default",
    ) -> ThronfigSubclassT:
        """
        `ignore_unknown_fields`: if True, will silently ignore field names not declared in
          the Thronfig dataclass declaration(s). If False, will throw on unknown field
          names. If 'default', will use `ThronfigDefaultBehavior.ignore_unknown_fields`
        """
        loaded_dict = json.loads(json_string)
        return cls.from_dict(loaded_dict, ignore_unknown_fields=ignore_unknown_fields)

    @classmethod
    def load_from_json_file(
        cls: Type[ThronfigSubclassT],
        fname_or_file: Union[str, os.PathLike, TextIO],
        ignore_unknown_fields: Union[bool, Literal["default"]] = "default",
        json_patch_fname: Optional[str] = None,
    ) -> ThronfigSubclassT:
        """
        `ignore_unknown_fields`: if True, will silently ignore field names not declared in
          the Thronfig dataclass declaration(s). If False, will throw on unknown field
          names. If 'default', will use `ThronfigDefaultBehavior.ignore_unknown_fields`
        """
        with _open_fname_or_file(fname_or_file, "r", treat_hyphen_path_as_stdin=True) as f:
            loaded_dict = json.load(f)
            if json_patch_fname is not None:
                # the patch file cannot be - (stdin)
                with _open_fname_or_file(json_patch_fname, "r") as pf:
                    _patch_dict_inplace(loaded_dict, json.load(pf))
            return cls.from_dict(loaded_dict, ignore_unknown_fields=ignore_unknown_fields)

    def typecheck_and_convert(
        self, ignore_unknown_fields: Union[bool, Literal["default"]] = "default"
    ):
        """
        Typechecks and converts values in the current Thronfig object to match the declared
        types. Any dict whose fields satisfy the fields of its declared Thronfig type will
        turn into an instance of that Thronfig type.

        `ignore_unknown_fields`: if True, will silently ignore field names not declared in
          the Thronfig dataclass declaration(s). If False, will throw on unknown field
          names. If 'default', will use `ThronfigDefaultBehavior.ignore_unknown_fields`
        """
        loader = _Loader(
            self.__class__.__qualname__,
            _resolve_ignore_unknown_fields(ignore_unknown_fields),
        )
        converted = loader.go("", (), self.__class__, self, 0, False)
        assert isinstance(converted, self.__class__)
        self.__replace_shallow(converted)

    @classmethod
    def __register_argparsers_recursively(
        cls,
        parent_argparser_or_group: Union[argparse.ArgumentParser, argparse._ArgumentGroup],
        argparse_prefix: str,
        config_fields_mapped_from_namespace_fields: Optional[Sequence[str]],
        args_required_if_no_default: bool = False,
    ):
        _register_argparsers_recursively(
            cls,
            parent_argparser_or_group,
            argparse_prefix,
            config_fields_mapped_from_namespace_fields,
            args_required_if_no_default,
        )

    def patch_from_command_line_args(
        self,
        args: Optional[Sequence[str]] = None,
        extend_existing_parser: Optional[argparse.ArgumentParser] = None,
        map_namespace_fields_to_config_fields: Optional[Mapping[str, str]] = None,
        ignore_unknown_fields=True,
        expect_all_args_to_be_known=True,
        top_level_argparse_prefix: str = "",
        prog=None,
        usage=None,
        description=None,
        epilog=None,
        parents=[],
        formatter_class=argparse.HelpFormatter,
        prefix_chars="-",
        fromfile_prefix_chars=None,
        argument_default=None,
        conflict_handler="error",
        add_help=True,
        allow_abbrev=False,
    ) -> Sequence[str]:
        parser = (
            argparse.ArgumentParser(
                prog,
                usage,
                description,
                epilog,
                parents,
                formatter_class,
                prefix_chars,
                fromfile_prefix_chars,
                argument_default,
                conflict_handler,
                add_help,
                allow_abbrev,
            )
            if extend_existing_parser is None
            else extend_existing_parser
        )
        _register_argparsers_recursively(
            type(self),
            parser,
            top_level_argparse_prefix,
            tuple(map_namespace_fields_to_config_fields.values())
            if map_namespace_fields_to_config_fields
            else None,
        )

        namespace, remains = _parse_args_mine(parser, args, expect_all_args_to_be_known)
        # if map_namespace_fields_to_config_fields is present, we patch those into the
        # namespace._patch_dict now, might cover some no-default config fields
        if map_namespace_fields_to_config_fields:
            for (
                namespace_field,
                config_field,
            ) in map_namespace_fields_to_config_fields.items():
                if not hasattr(namespace, namespace_field):
                    raise ConfigArgumentPatchingError(
                        f"cannot map namespace field {namespace_field} to config field {config_field}: parser namespace has no such field '{namespace_field}'"
                    )
                _ThronfigArgparseAction.read_in_option_strings(
                    namespace, getattr(namespace, namespace_field), "--" + config_field
                )

        self.__replace_shallow(
            replace(
                self.from_dict(
                    asdict(self),
                    patch_dict=namespace._patch_dict,
                    ignore_unknown_fields=ignore_unknown_fields,
                )
            )
        )
        return remains

    @classmethod
    def parse_args(
        cls: Type[ThronfigSubclassT],
        config_argname: str,
        args: Optional[Sequence[str]] = None,
        extend_existing_parser: Optional[argparse.ArgumentParser] = None,
        map_namespace_fields_to_config_fields: Optional[Mapping[str, str]] = None,
        ignore_unknown_fields=True,
        expect_all_args_to_be_known=True,
        top_level_argparse_prefix: str = "",
        prog=None,
        usage=None,
        description=None,
        epilog=None,
        parents=[],
        formatter_class=argparse.HelpFormatter,
        prefix_chars="-",
        fromfile_prefix_chars=None,
        argument_default=None,
        conflict_handler="error",
        add_help=True,
        allow_abbrev=False,
    ) -> Tuple[ThronfigSubclassT, argparse.Namespace]:
        """
        one-liner to call in your main function. This will
        - build/extend an ArgumentParser with a long argument (e.g. --argname) named
          config_argname that takes a config file path and is to be parsed as the class type
        - adds command line arguments that, when specified, will patch/override values in
          the file-loaded config of the options, i.e. --sub.sub1.field1 1234 will override
          the field "field1" in the sub-config at field "sub1" in the subconfig at field
          "sub" with the value 1234.

        The `map_namespace_fields_to_config_fields` is a mapping of (key, value) where
        namespace.{key} will be filled in as the value for the --{value} optional argument.
        (Note that you shouldn't specify the '--' prefix in the mapping.) This is useful for
        when there are multiple ways in the argparse CLI to satisfy/fill in a config field
        (i.e. a positional argument)

        Note that this function is more 'fused' than merely being a composition of
        cls.load_from_json_file and cls.patch_from_command_line_args. It will apply the
        command line patches directly on the parsed dict from the json file, and so
        typechecking happens only once on the final patched dataclass. Contrast that to
        using cls.load_from_json_file and then cls.patch_from_command_line_args separately,
        which will trigger a typecheck after each step.
        """
        parser = (
            argparse.ArgumentParser(
                prog,
                usage,
                description,
                epilog,
                parents,
                formatter_class,
                prefix_chars,
                fromfile_prefix_chars,
                argument_default,
                conflict_handler,
                add_help,
                allow_abbrev,
            )
            if extend_existing_parser is None
            else extend_existing_parser
        )
        config_file_arg = parser.add_argument(
            f"-{config_argname[0]}",
            f"--{config_argname}",
            type=str,  # this used to be FileType, but that's deprecated in py 3.14
            help="config file",
        )
        parser_without_patch_options = deepcopy(parser)
        _register_argparsers_recursively(
            cls,
            parser,
            top_level_argparse_prefix,
            config_fields_mapped_from_namespace_fields=tuple(
                map_namespace_fields_to_config_fields.values()
            )
            if map_namespace_fields_to_config_fields
            else None,
        )

        namespace, remains = _parse_args_mine(parser, args, expect_all_args_to_be_known)

        # if map_namespace_fields_to_config_fields is present, we patch those into the
        # namespace._patch_dict now, might cover some no-default config fields
        def __patch_namespace_with_mapping(_namespace):
            if map_namespace_fields_to_config_fields:
                for (
                    namespace_field,
                    config_field,
                ) in map_namespace_fields_to_config_fields.items():
                    if not hasattr(_namespace, namespace_field):
                        raise ConfigArgumentPatchingError(
                            f"cannot map namespace field {namespace_field} to config field {config_field}: parser namespace has no such field '{namespace_field}'"
                        )
                    _ThronfigArgparseAction.read_in_option_strings(
                        _namespace, getattr(namespace, namespace_field), "--" + config_field
                    )

        __patch_namespace_with_mapping(namespace)

        if (config_file_arg_result := getattr(namespace, config_argname)) is None:
            # this means no config file was loaded.
            loaded_dict = {}
            # however, the whole config might already be present inside the default dict
            # together with namespace._patch_dict, which we could try and convert right away
            # to save some effort; if anything is missing we should get a typecheck err

            if ThronfigDefaultBehavior.catch_missing_arguments_during_typecheck_not_argparse:
                # all arguments are optional, and catch missing ones at typecheck time. this
                # seems fine and consistent, just looks worse if we're going for as close to
                # stock argparse behavior as possible
                return (
                    cls.from_dict(
                        loaded_dict,
                        patch_dict=namespace._patch_dict,
                        ignore_unknown_fields=ignore_unknown_fields,
                    ),
                    namespace,
                )

            try:
                return (
                    cls.from_dict(
                        loaded_dict,
                        patch_dict=namespace._patch_dict,
                        ignore_unknown_fields=ignore_unknown_fields,
                    ),
                    namespace,
                )
            except ConfigDoesNotTypecheck:
                # okay NOW we're sure that we should redo argparse with args mandatory to
                # give a better error message telling the user to supply all args if no file
                pass

            # redo the argparse, except now all the options are mandatory. The whole config
            # will now come from command line args since there was no config file loaded!
            parser = parser_without_patch_options
            _register_argparsers_recursively(
                cls,
                parser,
                top_level_argparse_prefix,
                tuple(map_namespace_fields_to_config_fields.values())
                if map_namespace_fields_to_config_fields
                else None,
                args_required_if_no_default=True,
            )

            def __override_parser_error_func(message: str):
                from gettext import gettext

                parser.print_usage(sys.stderr)
                parser.exit(
                    2,
                    gettext(f"{parser.prog}: error: {message}\n")
                    + f"    (All config field --options without a default value declared are now required, due to config filepath argument {'/'.join(config_file_arg.option_strings)} being not specified and the defaults not being sufficient)\n",
                )

            parser.error = __override_parser_error_func
            namespace, remains = _parse_args_mine(parser, args, expect_all_args_to_be_known)
            __patch_namespace_with_mapping(namespace)
        else:
            with _open_fname_or_file(
                config_file_arg_result, "r", treat_hyphen_path_as_stdin=True
            ) as f:
                loaded_dict = json.load(f)

        return (
            cls.from_dict(
                loaded_dict,
                patch_dict=namespace._patch_dict,
                ignore_unknown_fields=ignore_unknown_fields,
            ),
            namespace,
        )

    def to_dict(self) -> dict:
        """JSON-able dict of this config; see `thronf.dump`"""
        return dump(self)

    def to_json_string(self, pretty: bool = False) -> str:
        return json.dumps(self.to_dict(), indent=None if not pretty else 2)

    def save_to_json_file(
        self,
        fname_or_file: Union[str, os.PathLike, TextIO],
    ):
        with _open_fname_or_file(fname_or_file, "w") as f:
            json.dump(self.to_dict(), f, indent=2)


def _register_argparsers_recursively(
    cls: type,
    parent_argparser_or_group: Union[argparse.ArgumentParser, argparse._ArgumentGroup],
    argparse_prefix: str,
    config_fields_mapped_from_namespace_fields: Optional[Sequence[str]],
    args_required_if_no_default: bool = False,
):
    for fieldspec in fields(cls):
        fieldname = fieldspec.name
        fieldtype = _unwrap_type(_field_types(cls)[fieldname])
        if args_required_if_no_default:
            this_arg_is_required = isinstance(
                _get_default_field_value(cls, fieldspec, value_for_nodefaults=MISSING),
                _MISSING_TYPE,
            )
        else:
            this_arg_is_required = False

        # strip optional from fieldtype
        found_none_in_union = False
        if get_origin(fieldtype) in _uniontypes:
            _args = get_args(fieldtype)
            args_without_none = tuple(arg for arg in _args if arg is not type(None))
            if (_n_args_without_none := len(args_without_none)) == 1:
                fieldtype = _unwrap_type(args_without_none[0])
            if _n_args_without_none < len(_args):
                found_none_in_union = True

        if get_origin(fieldtype) is None and _is_dataclass_type(fieldtype):
            child_argparser_prefix = argparse_prefix + (
                fieldname if argparse_prefix == "" else "." + fieldname
            )
            parent_argparser_or_group.add_argument_group(child_argparser_prefix)

            # always offer the ability to specify the whole complex field as JSON string
            # but this is never a required argument
            accessor_string = child_argparser_prefix
            # register just the field as well since we might want to say
            # None for the whole Optional[Thronfig]-typed field
            has_map_from_namespace = (
                config_fields_mapped_from_namespace_fields
                and accessor_string in config_fields_mapped_from_namespace_fields
            )
            parent_argparser_or_group.add_argument(
                "--" + accessor_string,
                action=_ThronfigArgparseAction,
                type=_ArgTypeReader(fieldtype),
                dest=None,
                nargs=None,
                required=False,  # subfields will be registered, so this is always optional
            )

            _register_argparsers_recursively(
                fieldtype,
                parent_argparser_or_group,
                child_argparser_prefix,
                config_fields_mapped_from_namespace_fields,
                args_required_if_no_default=False,
            )
        else:
            accessor_string = argparse_prefix + (
                fieldname if argparse_prefix == "" else "." + fieldname
            )
            has_map_from_namespace = (
                config_fields_mapped_from_namespace_fields
                and accessor_string in config_fields_mapped_from_namespace_fields
            )
            origin = get_origin(fieldtype)
            _args = get_args(fieldtype)

            choices = _args if origin is Literal else None
            # allow null as one of the argparse choices if the field was an Optional
            if choices and found_none_in_union:
                choices = choices + (None,)
            # allow Sequence[T], list[T], set[T] and Tuple[T,...] to be specified as a
            # space-separated list of T values as per argparse nargs="*"
            # and allow Tuple[A,B,C] as a space-sep list of exact len(_args), e.g. 3 args
            if (origin in _SEQUENCE_ORIGINS + _SET_ORIGINS and len(_args) == 1) or (
                origin is tuple and len(_args) == 2 and _args[1] is Ellipsis
            ):
                typereader = _ArgTypeReader(_args[0])
                nargs = "*"
            elif origin is tuple:
                typereader = _ArgTupleTypesReader(_args)
                nargs = len(_args)
            else:
                typereader = _ArgTypeReader(fieldtype)
                nargs = None

            parent_argparser_or_group.add_argument(
                "--" + accessor_string,
                action=_ThronfigArgparseAction,
                type=typereader,
                dest=None,
                # nargs="*" if is_seq else None, # hmm, should we do this
                nargs=nargs,
                required=this_arg_is_required if not has_map_from_namespace else False,
                choices=choices,
            )


# then a final goodie inspired by pyrallis: a main-wrapper that auto-populates some defaults
# and sets up everything incl. patch args and an arg to read config from file
def thronfigure(main_func: Callable[[ThronfigSubclassT], _T]) -> Callable[[], _T]:
    config_argname = None
    config_type: Optional[Type[ThronfigSubclassT]] = None
    already_chosen = False
    try:
        annotations = get_type_hints(main_func)
    except Exception:
        annotations = dict(main_func.__annotations__)
    for key, ty in annotations.items():
        if key == "return":
            continue
        if not (isinstance(ty, type) and issubclass(ty, Thronfig)):
            continue
        # first ty that is a subclass of Thronfig is taken to be the config arg
        if already_chosen:
            # this means there was a second arg that is also annotated Thronfig
            raise TypeError(
                f"Function wrapped by @thronfigure contains more than one input argument annotated with a Thronfig subclass! It must have only one."
            )
        config_argname = key
        config_type = ty  # type: ignore
        already_chosen = True

    if config_argname is None or config_type is None:
        raise TypeError(
            "Function wrapped by @thronfigure must contain exactly one input argument annotated with a Thronfig subclass type"
        )

    @wraps(main_func)
    def wrapped():
        return main_func(config_type.parse_args(config_argname)[0])

    return wrapped
