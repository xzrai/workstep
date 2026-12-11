"""Parse protocol XML whose format does not allow document type declarations."""

from xml.etree.ElementTree import Element, ParseError, TreeBuilder, XMLParser


class _NoDoctypeTreeBuilder(TreeBuilder):
    """在解析器识别到文档类型声明时立即拒绝。"""

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        """禁止文档类型及其声明的实体。"""
        raise ParseError("Document type declarations are not allowed")


def parse_protocol_xml(data: str | bytes) -> Element:
    """保留解析器对输入编码的处理，同时拒绝所有文档类型声明。"""
    parser = XMLParser(target=_NoDoctypeTreeBuilder())
    parser.feed(data)
    return parser.close()
