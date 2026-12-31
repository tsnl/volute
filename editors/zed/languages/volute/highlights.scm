; Of the patterns that capture a node, the last one colors it.

(module_path
  (name) @module)

(hole) @variable.special

(param
  name: (name) @variable.parameter)

(handler_param
  name: (name) @variable.parameter)

(field_decl
  name: (name) @property)

(field_init
  name: (name) @property)

(field_pattern
  name: (name) @property)

(field_expr
  member: (name) @property)

(binding
  name: (name) @function
  value: [
    (function_definition)
    (lambda_expr)
    (extern_expr)
  ])

(local_binding
  name: (name) @function
  value: (lambda_expr))

(field_init
  name: (name) @function
  value: [
    (field_function)
    (lambda_expr)
  ])

(call_expr
  function: (name_expr
    name: (name) @function))

(call_expr
  function: (field_expr
    member: (name) @function))

; A type is a value like any other, so only its name tells it apart: the
; builtin ones are known, and the rest begin with a capital by convention.
((name) @type
  (#match? @type "^[A-Z]"))

((name) @type.builtin
  (#any-of? @type.builtin
    "i32" "i64" "u8" "u32" "u64" "usize" "f32" "f64"
    "bool" "unit" "Type" "Effects" "Span" "IO" "Div" "Inhabited"))

(comment) @comment

(string_literal) @string

[
  (int_literal)
  (float_literal)
] @number

[
  "true"
  "false"
] @boolean

; The grammar's reserved words but the booleans.
[
  "struct"
  "enum"
  "impl"
  "using"
  "import"
  "match"
  "and"
  "or"
  "if"
  "else"
  "extern"
  "from"
  "lambda"
  "Fn"
] @keyword

[
  "+"
  "-"
  "*"
  "/"
  "%"
  "=="
  "!="
  "<"
  "<="
  ">"
  ">="
  "<<"
  ">>"
  "&"
  "^"
  "|"
  "!"
  "~"
  ":="
  "="
  "=>"
  "..."
] @operator

[
  "("
  ")"
  "["
  "]"
  "{"
  "}"
] @punctuation.bracket

[
  ","
  "."
  ":"
  ";"
] @punctuation.delimiter
