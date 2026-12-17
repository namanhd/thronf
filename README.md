# thronf

A minimal library for declarative configs with typechecking and argument parsing.

Mostly for use in my own projects (since 2024), here as a repo for installing with `pip`. Requires python >= 3.9.

```
pip install https://github.com/namanhd/thronf/archive/main.zip
```

Consider this to be under active development, though all versions should be backward-compatible.

## Usage

Example:
```python
from typing import Sequence, Optional
from dataclasses import dataclass
from thronf import Thronfig, thronfigure


@dataclass
class Subfig(Thronfig):
    greeting: str


@dataclass
class Testfig(Thronfig):
    num: int
    nums: Sequence[int]
    opt: Optional[Subfig]
    optseqopt: Optional[Sequence[Optional[Subfig]]]
    arr2d: Sequence[Sequence[int]]
    arr2dsub: Sequence[Sequence[Subfig]]

@thronfigure
def main(config: Testfig):
    print(config)

if __name__ == "__main__":
    main()
```

The fastest way to use thronfig is via `@thronfigure` on a main function. The
name of the Thronfig-subclass-typed argument to the decorated main function will
be used as the option string for specifying a config file to load, and we'll
also get command line options to override every field in the specified
dataclass. e.g. with the above Thronfigs, we'll get the command line options
```bash
    --help (-h)
    --config (-c)
    --num
    --nums
    --opt           # (for when you want to specify --opt None, since its type is Optional[Subfig])
    --opt.greeting  # (for specifying a non-None complex field, by directly specifying the value inside)
    --optseqopt
    --arr2d
    --arr2dsub
```

Top-level Sequence-typed or Tuple-typed values can be specified 'spread', with
items separated by spaces (like argparse's `nargs` behavior); however, deeper
nested sequence values can't, and must be specified as JSON strings:
```bash
    --nums 1 2 3
    # this has type Sequence[int], so the ints can be specified space-separated
    # like with usual nargs in ArgumentParser

    --arr2d '[1,2,3]' '[4,5]'
    # this has type Sequence[Sequence[int]], where the top-level Sequence parsing
    # is space-separated, but the inner Sequences must be JSON
```
Nested Thronfig types will have their fields exposed as arguments as well, unless nested
within a Sequence or Tuple type:
```bash
    --opt.greeting Hello
    # the 'opt' field has type Optional[Subfig], and Subfig has a field 'greeting' of type str
```
Every field that has a registered command-line argument can take a JSON string to fully specify its value. In this example, this works together with the `nargs`-like space-separated sequence item parsing; the resulting value is a 1-tuple containing the Subfig: `optseqopt=(Subfig(greeting='ahoy'),)`.
```bash
    --optseqopt '{"greeting":"ahoy"}'
```

Extra affordances for value parsing include the ability to say either None or
null to specify None, and technically the ability to not quote strings (because
a JSON string for a bare string value needs redundant quotes when written out on
the command line: `'"string"'`.)

The config file argument allows passing in either the path to a JSON file, or `-` which will take in the JSON string from stdin. File-loaded values from the config file argument will be overridden by command line arguments, if there are any.

Other ways to load a config and patch values onto a config:
- `<your Thronfig subclass>.parse_args(...)`
    will create (or extend) an ArgumentParser, adding command line options for reading in a file
    from path or stdin (-), as well as command line options that, when specified, will
    override values on top of those from the file.

- `<your Thronfig subclass instance>.patch_from_command_line_args(...)`
will read command line args to override values on an existing config instance

## Plain dataclasses

Any dataclass, even without subclassing `Thronfig`, can be loaded from and
dumped to JSON-able dicts in place:

```python
from __future__ import annotations
from dataclasses import dataclass, field
import thronf

@dataclass(frozen=True)
class Leaf:
    name: str
    weight: float | None = None   # `X | Y` in string annotations needs python >= 3.10

@dataclass
class Tree:
    leaves: list[Leaf] = field(default_factory=list)
    counts: dict[int, int] = field(default_factory=dict)

tree = thronf.load(Tree, {"leaves": [{"name": "a"}], "counts": {"1": 2}})
d = thronf.dump(tree)            # {"leaves": [{"name": "a", "weight": None}], "counts": {"1": 2}}
s = thronf.dumps(tree, indent=2)
assert thronf.loads(Tree, s) == tree
```

- Field annotations are resolved in the dataclass's own module (`typing.get_type_hints`),
  so `from __future__ import annotations`, nested dataclasses and module-level type aliases
  work. Missing fields get the dataclass's declared defaults. Frozen dataclasses are fine.
- `ignore_unknown_fields=False` raises `ConfigDoesNotTypecheck` on undeclared keys
  (`"default"` uses `ThronfigDefaultBehavior.ignore_unknown_fields`).
- Containers: `list[T]` loads as a list; `tuple[...]` and `Sequence[T]` load as tuples;
  `set[T]` / `frozenset[T]` load from lists and dump as sorted lists; `dict[K, V]` with
  `K` = `int`, `float` or `bool` stores keys as strings in JSON and parses them back.
  Enums dump as their values.
- Custom types: register hooks used on both load and dump, matched by
  `typing.get_origin(t) or t` (and subclasses):
  ```python
  thronf.register_type(MyVec, dump=lambda v: v.xs, load=lambda d: MyVec(*d))
  thronf.register_numpy()  # ndarray <-> nested lists (dtype from NDArray[np.float64]), numpy scalars
  ```
  If the load hook throws, the value is rejected. If this happens while expecting a registered type inside a `Union`, the next union branch is tried.
- Unions of dataclasses: by default the first branch that typechecks wins. To make them
  unambiguous, either give each member a `Literal`-typed tag field (e.g.
  `kind: Literal["circle"] = "circle"`), or dump with `tag_unions=True`, which writes a
  `"__type__": "ClassName"` entry for values in unions of several dataclasses. The tag key
  is always honored on load; it is configurable via `ThronfigDefaultBehavior.union_tag_key`
  (and `ThronfigDefaultBehavior.tag_unions_on_dump` sets the dump default).
- Floats round-trip exactly through `dump` -> `json` -> `load`; `inf`/`nan` use Python's
  JSON `Infinity`/`NaN`.

`Thronfig.to_dict` / `to_json_string` / `save_to_json_file` now go through `thronf.dump`,
so configs containing sets, non-str dict keys or registered custom types serialize to JSON.

Python 3.9 is supported, but there `X | Y` unions written in string annotations cannot be
evaluated; use `Optional[...]` / `Union[...]` in Python 3.9.
