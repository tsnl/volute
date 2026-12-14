#include "volute_runtime.h"

#include <libxml/parser.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    VoluteSpan name, attributes, children;
} Element;

typedef struct {
    VoluteSpan name, value;
} Attribute;

typedef union {
    struct { uint32_t tag; VoluteSpan value; } characters;
    struct { uint32_t tag; Element element; } child;
} Node;

typedef struct {
    int32_t line, column;
    VoluteSpan message;
} Error;

typedef VOLUTE_RESULT(Element, Error) Parsed;

static Element element_of(const xmlNode *node);
static VoluteSpan text_of(const char *string);

static void error(Parsed *out, int line, int column, const char *message) {
    out->err.tag = VOLUTE_ERR;
    out->err.error = (Error){ line, column, text_of(message) };
}

void volute_xml_parse(Parsed *out, const VoluteSpan *source) {
    if (!source->len || source->len > INT_MAX) {
        error(out, 1, 1, source->len ? "XML input too long" : "Empty document");
        return;
    }
    xmlParserCtxt *parser = xmlNewParserCtxt();
    if (!parser) abort();
    xmlDoc *doc = xmlCtxtReadMemory(parser, (const char *)source->data, (int)source->len, NULL, "UTF-8",
                                   XML_PARSE_NO_XXE | XML_PARSE_NOERROR | XML_PARSE_NOWARNING);
    const xmlError *problem = xmlCtxtGetLastError(parser);
    if (problem && problem->level >= XML_ERR_ERROR) {
        error(out, problem->line, problem->int2, problem->message);
    } else if (!doc) {
        error(out, 1, 1, "Invalid document");
    } else if (doc->intSubset || doc->extSubset) {
        error(out, 1, 1, "Document types are not supported");
    } else {
        out->ok.tag = VOLUTE_OK;
        out->ok.value = element_of(xmlDocGetRootElement(doc));
    }
    xmlFreeDoc(doc);
    xmlFreeParserCtxt(parser);
}

static VoluteSpan name_of(const xmlNs *ns, const xmlChar *name) {
    if (!ns || !ns->prefix) return text_of((const char *)name);
    xmlChar *qualified = xmlBuildQName(name, ns->prefix, NULL, 0);
    VoluteSpan text = text_of((char *)qualified);
    xmlFree(qualified);
    return text;
}

static int characters(const xmlNode *node) {
    return node->type == XML_TEXT_NODE || node->type == XML_CDATA_SECTION_NODE;
}

static Element element_of(const xmlNode *node) {
    Element element = { .name = name_of(node->ns, node->name) };
    size_t count = 0;
    for (const xmlAttr *a = node->properties; a; a = a->next) ++count;
    Attribute *attributes = volute_alloc_span(&element.attributes, count, sizeof *attributes, "Span(Attribute)");
    for (const xmlAttr *a = node->properties; a; a = a->next) {
        xmlChar *value = xmlNodeGetContent((const xmlNode *)a);
        *attributes++ = (Attribute){ name_of(a->ns, a->name), text_of((char *)value) };
        xmlFree(value);
    }
    count = 0;
    for (const xmlNode *n = node->children; n; n = n->next) {
        if (characters(n) || n->type == XML_ELEMENT_NODE) ++count;
    }
    Node *children = volute_alloc_span(&element.children, count, sizeof *children, "Span(Node)");
    for (const xmlNode *n = node->children; n; n = n->next) {
        if (characters(n)) {
            *children++ = (Node){ .characters = { 0, text_of((const char *)n->content) } };
        } else if (n->type == XML_ELEMENT_NODE) {
            *children++ = (Node){ .child = { 1, element_of(n) } };
        }
    }
    return element;
}

static VoluteSpan text_of(const char *string) {
    VoluteSpan text;
    size_t length = strlen(string);
    void *bytes = volute_alloc_span(&text, length, 1, "Text");
    if (length) memcpy(bytes, string, length);
    return text;
}
