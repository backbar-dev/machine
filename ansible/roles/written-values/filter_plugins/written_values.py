"""Filters that write a setting into a file so that it is read back as the one
value it was. A role that writes settings names this role as a dependency
(meta/main.yml), and docs/05, "How a setting is written into a file", says
which filter each kind of file takes. scripts/tests/test_written_values.py
renders every template and inline text in ansible/ and fails when a value is
written without one.

A filter that cannot write the value as one value stops the play. The message
names no value, because a value could be private.
"""
import re

try:
    from ansible.errors import AnsibleFilterError as Refused
except ImportError:  # the tests can run without Ansible
    Refused = ValueError

CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
WORD = re.compile(r"[A-Za-z0-9_@%+=:,./-]+")
# sudoers gives words that begin with a capital a meaning of their own.
USER = re.compile(r"[a-z_][A-Za-z0-9_.-]*")
SIZE = re.compile(r"[1-9][0-9]*[kmgKMG]|[1-9][0-9]?%|100%")
# A selection line of aide.conf, or the one group that the role defines.
AIDE = re.compile(r"[!=]?/.*|DeployConf\s*=\s*InodeData\+Checksums")


def one_line(value):
    """The rest of a line, for a file whose reader takes it as it stands."""
    text = str(value)
    text = text[:-1] if text.endswith("\n") else text
    if CONTROL.search(text):
        raise Refused("a value written here must be a single line")
    return text


def one_word(value):
    """A word that needs no quoting, for a file or a list that has no quotes."""
    text = one_line(value)
    if not WORD.fullmatch(text):
        raise Refused("a value written here must be one word, of letters, digits and _ @ % + = : , . / -")
    return text


def user_name(value):
    """The name of an account, for sudoers."""
    text = one_line(value)
    if not USER.fullmatch(text):
        raise Refused("a value written here must be the name of one account, and begin with a small letter")
    return text


def re_text(value):
    """The replacement text of a `replace` task, in which a backslash is special."""
    return one_line(value).replace("\\", "\\\\")


def one_of(value, choices):
    """One of the values that the role knows, such as the two files it may edit."""
    if value not in choices:
        raise Refused(f"a value used here must be one of {', '.join(choices)}")
    return value


def size_limit(value):
    """The size of a file system in memory. 0 would mean no limit."""
    text = one_line(value)
    if not SIZE.fullmatch(text):
        raise Refused("a size written here must be a whole number above 0 with k, m or g after it, or a percentage up to 100%")
    return text


def aide_rule(value):
    """A line of aide.conf that selects files. Other lines set options of AIDE."""
    text = one_line(value).strip()
    if not AIDE.fullmatch(text) or "@@" in text:
        raise Refused("an AIDE rule written here must begin with a path, with ! or = before it where needed, and hold no @@")
    return text


def joined_by(values, separator):
    """A list as one text. An element that holds the separator would become two."""
    words = [one_line(v) for v in values]
    if any(separator in w or not w for w in words):
        raise Refused(f"an entry of a list written here may not be empty or hold {separator!r}")
    return separator.join(words)


def unit_value(value):
    """A systemd setting in which systemd expands nothing, such as MemoryMax=."""
    text = one_line(value)
    if text.rstrip().endswith("\\"):
        raise Refused("a value written into a systemd file may not end in a backslash")
    return text


def unit_text(value):
    """A systemd setting in which systemd expands %, such as OnCalendar= or Description=."""
    return unit_value(value).replace("%", "%%")


def unit_env(value, name):
    """The one assignment of an Environment= line, in systemd's quotes."""
    text = one_line(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{name}={text}"'


class FilterModule:
    def filters(self):
        return {f.__name__: f for f in (one_line, one_word, user_name, re_text, one_of, size_limit, aide_rule, joined_by, unit_value, unit_text, unit_env)}
