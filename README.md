# thronf

A minimal library for declarative configs with typechecking and argument parsing.

Mostly for use in my own projects (since 2024), here as a repo for installing with `pip`. Requires python >= 3.9 (or maybe >=3.8?)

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
