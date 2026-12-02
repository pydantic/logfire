from _typeshed import Incomplete
from typing import Any, Literal, NotRequired, TypeVar, TypedDict

T = TypeVar('T')
DataType: Incomplete
DateFormat: Incomplete
IPFormat: Incomplete
Format: Incomplete

class _Items(TypedDict):
    items: JSONSchema

class _PrefixItems(TypedDict):
    prefixItems: list[JSONSchema]

_ArrayBase = TypedDict('_ArrayBase', {'type': Literal['array'], 'x-python-datatype': Literal['tuple', 'deque', 'set', 'frozenset', 'ndarray'], 'x-columns': NotRequired[list[str]], 'x-indices': NotRequired[list[Any]], 'x-shape': NotRequired[list[int]], 'x-dtype': NotRequired[str]})

class _ArrayItems(_ArrayBase, _Items): ...
class _ArrayPrefixItems(_ArrayBase, _PrefixItems): ...

ArraySchema: Incomplete
_PropertyDataType = TypedDict('_PropertyDataType', {'x-python-datatype': DataType}, total=False)
Type: Incomplete

class _Property(_PropertyDataType, total=False):
    type: Type
    title: str
    format: Format
    properties: dict[str, JSONSchema]
    additionalProperties: JSONSchema

JSONSchema: Incomplete
