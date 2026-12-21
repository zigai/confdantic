from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from io import StringIO
from types import ModuleType
from typing import TYPE_CHECKING, Any

from confdantic.errors import InvalidKeyPathError, MalformedDocumentError, MultipleDocumentsError
from confdantic.formats.base import MAX_DOCUMENT_DEPTH, RenderOptions, ValueLocation
from confdantic.io import decode_utf8_sig
from confdantic.plan import get_model_plan
from confdantic.values import ConfigValue, serialize_value

if TYPE_CHECKING:
    from confdantic.plan import ModelPlan


def _require_ruamel() -> ModuleType:
    try:
        import ruamel.yaml
    except ImportError as exc:
        raise ImportError(
            "YAML support requires 'ruamel-yaml'; install with 'confdantic[yaml]'"
        ) from exc

    return ruamel.yaml


def commented_value(value: Any, plan: ModelPlan[Any] | None) -> Any:  # noqa: ANN401
    """Wrap a config-keyed document in ruamel containers with field comments attached."""
    _require_ruamel()
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    if isinstance(value, dict):
        result = CommentedMap()
        for key, child in value.items():
            spec = plan.by_key.get(key) if plan is not None else None
            child_plan = (
                get_model_plan(spec.nested_models[0])
                if spec and len(spec.nested_models) == 1
                else None
            )
            result[key] = commented_value(child, child_plan)
            comment = spec.get_comment(fmt="yaml") if spec else None
            if comment:
                result.yaml_add_eol_comment(comment, key)

        return result

    if isinstance(value, list):
        result = CommentedSeq()
        result.extend(commented_value(child, plan) for child in value)
        return result

    return value


class YAML:
    name = "yaml"
    extensions = (".yaml", ".yml")

    def decode(self, data: bytes) -> Mapping[str, Any]:
        ruamel_yaml = _require_ruamel()
        from ruamel.yaml.constructor import DuplicateKeyError
        from ruamel.yaml.nodes import MappingNode

        yaml = ruamel_yaml.YAML()
        yaml.preserve_quotes = True
        try:
            nodes = list(yaml.compose_all(decode_utf8_sig(data)))
            if len(nodes) > 1:
                raise MultipleDocumentsError(
                    "Multiple YAML documents found in single-document stream"
                )

            if not nodes or not isinstance(nodes[0], MappingNode):
                raise MalformedDocumentError("YAML document root must be a mapping")

            _check_nodes(nodes[0])
            document = yaml.constructor.construct_document(nodes[0])
            if not isinstance(document, Mapping):
                raise MalformedDocumentError("YAML document root must be a mapping")
        except DuplicateKeyError:
            message = "Duplicate key in YAML document"
        except (ruamel_yaml.YAMLError, TypeError, ValueError, IndexError, RecursionError):
            message = "Invalid YAML document"
        else:
            return document

        raise MalformedDocumentError(message)

    def encode(
        self,
        document: Mapping[str, Any],
        *,
        plan: ModelPlan[Any] | None,
        options: RenderOptions,
    ) -> bytes:
        ruamel_yaml = _require_ruamel()
        from ruamel.yaml.representer import RepresenterError

        serialized = serialize_value(dict(document), options.serialize_unsupported)
        if not options.serialize_unsupported:
            _validate_yaml_value(serialized)

        serialized = _quote_next_line(serialized)
        if options.comments:
            serialized = commented_value(serialized, plan)

        yaml = ruamel_yaml.YAML()
        yaml.indent(mapping=2, sequence=4, offset=2)
        yaml.preserve_quotes = True
        stream = StringIO()
        try:
            yaml.dump(serialized, stream)
        except RepresenterError:
            raise TypeError(
                "Document contains a value that is not YAML serializable; "
                "pass serialize_unsupported=True to save it as a string"
            ) from None

        return stream.getvalue().encode("utf-8")

    def locate(self, decoded: Mapping[str, Any], path: Sequence[str]) -> ValueLocation | None:  # noqa: C901
        if not path:
            return None

        commented_map_cls: type[Any] | None = None
        commented_seq_cls: type[Any] | None = None
        if "ruamel.yaml.comments" in sys.modules:
            comments_mod = sys.modules["ruamel.yaml.comments"]
            commented_map_cls = getattr(comments_mod, "CommentedMap", None)
            commented_seq_cls = getattr(comments_mod, "CommentedSeq", None)

        current: Any = decoded
        line: int | None = None
        for segment in path:
            if isinstance(current, Mapping) and segment in current:
                if commented_map_cls is not None and isinstance(current, commented_map_cls):
                    try:
                        position = current.lc.key(segment) or current.lc.value(segment)
                    except KeyError:
                        position = None

                    if position is not None:
                        line = position[0] + 1

                current = current[segment]
            elif isinstance(current, list) and segment.isdigit() and int(segment) < len(current):
                index = int(segment)
                if commented_seq_cls is not None and isinstance(current, commented_seq_cls):
                    try:
                        position = current.lc.item(index)
                    except KeyError:
                        position = None

                    if position is not None:
                        line = position[0] + 1

                current = current[index]
            else:
                return None

        return ValueLocation(line, str(current))

    def is_merge_anchor(self, decoded: Mapping[str, Any], path: Sequence[str]) -> bool:
        """Whether this mapping key defines an anchor referenced by a YAML merge."""
        if not path or "ruamel.yaml.comments" not in sys.modules:
            return False

        from ruamel.yaml.comments import CommentedMap, CommentedSeq

        current: Any = decoded
        for segment in path:
            if not isinstance(current, Mapping) or segment not in current:
                return False

            current = current[segment]

        if not isinstance(current, (CommentedMap, CommentedSeq)) or not current.anchor.value:
            return False

        def used(node: Any, seen: set[int]) -> bool:  # noqa: ANN401
            if id(node) in seen:
                return False

            seen.add(id(node))
            if isinstance(node, Mapping):
                if isinstance(node, CommentedMap) and any(
                    source is current for source in node.merge
                ):
                    return True

                return any(used(child, seen) for child in node.values())

            if isinstance(node, (list, tuple)):
                return any(used(child, seen) for child in node)

            return False

        return used(decoded, set())

    def edit(self, data: bytes, path: Sequence[str], value: ConfigValue) -> bytes:
        if not path:
            raise InvalidKeyPathError("Invalid empty key path")

        ruamel_yaml = _require_ruamel()
        from ruamel.yaml.comments import CommentedMap
        from ruamel.yaml.representer import RepresenterError
        from ruamel.yaml.util import load_yaml_guess_indent

        self.decode(data)
        yaml = ruamel_yaml.YAML()
        yaml.preserve_quotes = True
        try:
            doc, indent, offset = load_yaml_guess_indent(decode_utf8_sig(data), yaml=yaml)
        except (ruamel_yaml.YAMLError, TypeError, ValueError, IndexError, RecursionError):
            raise MalformedDocumentError("Invalid YAML document") from None

        if indent is not None:
            yaml.indent(mapping=indent, sequence=indent, offset=offset or 0)

        current: Any = doc
        for segment in path[:-1]:
            if segment not in current:
                current[_quote_next_line(segment)] = CommentedMap()
            elif not isinstance(current[segment], Mapping):
                raise InvalidKeyPathError(
                    f"Cannot traverse non-object at segment '{segment}' in key path"
                )

            current = current[segment]

        encoded_value = serialize_value(value, serialize_unsupported=False)
        _validate_yaml_value(encoded_value)
        current[_quote_next_line(path[-1])] = _quote_next_line(encoded_value)
        stream = StringIO()
        try:
            yaml.dump(doc, stream)
        except RepresenterError:
            raise TypeError(
                "Document contains a value that is not YAML serializable; "
                "pass serialize_unsupported=True to save it as a string"
            ) from None

        return stream.getvalue().encode("utf-8")


def _quote_next_line(value: Any) -> Any:  # noqa: ANN401
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString

    # ruamel writes NEL (U+0085) inside a single-quoted scalar as a line break,
    # so the value would not read back; only double quotes escape it as `\N`.
    if isinstance(value, str):
        return DoubleQuotedScalarString(value) if "\x85" in value else value

    if isinstance(value, dict):
        return {_quote_next_line(key): _quote_next_line(child) for key, child in value.items()}

    if isinstance(value, list):
        return [_quote_next_line(child) for child in value]

    return value


MAX_YAML_ALIAS_EXPANSION = 16_384


def _validate_yaml_value(value: Any) -> None:  # noqa: ANN401
    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            for key, child in current.items():
                if not isinstance(key, str):
                    raise TypeError(
                        "Configuration mapping keys must be strings; "
                        "pass serialize_unsupported=True to save them as strings"
                    )

                stack.append(child)
        elif isinstance(current, (set, frozenset)):
            raise TypeError(
                f"Object of type {type(current).__name__} is not YAML serializable; "
                "pass serialize_unsupported=True to save it as a string"
            )
        elif isinstance(current, (list, tuple)):
            stack.extend(current)


def _finalize_node(
    node: Any,  # noqa: ANN401
    visited: dict[int, tuple[int, int]],
    mapping_node_cls: type[Any],
    sequence_node_cls: type[Any],
) -> None:
    size = 1
    height = 0
    if isinstance(node, mapping_node_cls):
        for key, value in node.value:
            key_size, key_height = visited[id(key)]
            val_size, val_height = visited[id(value)]
            size += key_size + val_size
            height = max(height, key_height + 1, val_height + 1)
    elif isinstance(node, sequence_node_cls):
        for value in node.value:
            val_size, val_height = visited[id(value)]
            size += val_size
            height = max(height, val_height + 1)

    visited[id(node)] = (size, height)


def _push_node_children(
    node: Any,  # noqa: ANN401
    next_depth: int,
    stack: list[tuple[Any, int, bool]],
    mapping_node_cls: type[Any],
    sequence_node_cls: type[Any],
) -> None:
    if isinstance(node, mapping_node_cls):
        for key, value in node.value:
            if key.tag not in ("tag:yaml.org,2002:str", "tag:yaml.org,2002:merge"):
                raise MalformedDocumentError("Configuration mapping keys must be strings")

            stack.append((key, next_depth, False))
            stack.append((value, next_depth, False))
    elif isinstance(node, sequence_node_cls):
        stack.extend((value, next_depth, False) for value in node.value)


def _check_nodes(root: Any) -> None:  # noqa: ANN401
    from ruamel.yaml.nodes import MappingNode, SequenceNode

    visited: dict[int, tuple[int, int]] = {}
    active: set[int] = set()
    extra_nodes = 0
    stack: list[tuple[Any, int, bool]] = [(root, 0, False)]

    while stack:
        node, depth, leaving = stack.pop()
        node_id = id(node)
        if leaving:
            active.remove(node_id)
            _finalize_node(node, visited, MappingNode, SequenceNode)
            continue

        if depth > MAX_DOCUMENT_DEPTH:
            raise MalformedDocumentError(
                f"YAML document exceeds maximum nesting depth of {MAX_DOCUMENT_DEPTH}"
            )

        if node_id in active:
            raise MalformedDocumentError("Recursive YAML aliases are not supported")

        if node_id in visited:
            sub_size, sub_height = visited[node_id]
            if depth + sub_height > MAX_DOCUMENT_DEPTH:
                raise MalformedDocumentError(
                    f"YAML document exceeds maximum nesting depth of {MAX_DOCUMENT_DEPTH}"
                )

            extra_nodes += sub_size
            if extra_nodes > MAX_YAML_ALIAS_EXPANSION:
                raise MalformedDocumentError("YAML alias expansion exceeds maximum allowed size")

            continue

        active.add(node_id)
        stack.append((node, depth, True))
        _push_node_children(node, depth + 1, stack, MappingNode, SequenceNode)


__all__ = ["YAML", "commented_value"]
