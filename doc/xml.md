# XML

Add `//src/common:xml` to a Volute target's `deps` and import `common.xml`.
Parsing UTF-8 text returns a `Result(xml.Element, xml.Error)`. A caller can
fold over children without keeping a cursor or parser state.

```volute
import {
  common.xml
}

count = λ (source: Text) Result(usize, xml.Error) => (
  Answer = Result(usize, xml.Error);
  match (xml.parse(source)) {
    Result(xml.Element, xml.Error).Err { error } => Answer.Err { error = error },
    Result(xml.Element, xml.Error).Ok { value } => Answer.Ok {
      value = xml.fold(value, the(usize, 0), λ (n, child) => if (child.name == "command") n + 1 else n),
    },
  }
);
```

- `xml.attribute(element, name)` returns `Option(Text)`. An empty attribute
  is present and has value `""`.
- `xml.child(element, name)` returns the first matching child as
  `Option(xml.Element)`.
- `xml.fold(element, initial, step)` visits immediate child elements in
  document order. `xml.content(element)` concatenates text throughout
  the subtree.
- For mixed content, inspect `element.children` directly. Each node is
  `xml.Node.Characters { value }` or `xml.Node.Child { element }`.
  Text includes whitespace, decoded character references and CDATA.
  Names retain prefixes. Namespace declarations, processing instructions
  and comments are omitted.

The C adapter uses libxml2 with external entity loading disabled. It rejects
documents with a document type declaration. The parser and its document
are freed before the call returns. The immutable tree or the error's
`line`, `column` and `message` belong to Volute.

See [the XML tests](../src/common/xml_test.volute) and
[the Vulkan registry reader](../src/vulkan/registry.volute).
