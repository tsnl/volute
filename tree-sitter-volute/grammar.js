/**
 * @file Volute grammar for tree-sitter
 * @author Nikhil Idiculla <nikhil.idiculla@gmail.com>
 * @license Apache-2.0
 */

/// <reference types="tree-sitter-cli/dsl" />
// @ts-check

export default grammar({
    name: "volute",

    // Comments are extras, so they never decide a parse.
    extras: $ => [/\s/, $.comment],

    word: $ => $.name,

    // In a block, `f (x) ... = body;` defines a function and `f(x);` calls
    // one: what follows the parentheses tells them apart.
    conflicts: $ => [
        [$.local_binding, $.name_expr],
    ],

    reserved: {
        global: _ => [
            "struct", "enum", "impl", "export", "import", "derive", "cfg", "fmt",
            "include_str", "include_bytes", "match", "and", "or", "await", "if",
            "else", "true", "false", "extern", "intrinsic", "from", "lambda", "Fn",
        ],
    },

    rules: {
        // A file is one module: what it exports, what it imports, then its
        // bindings. A file that exports or imports nothing leaves that
        // clause out; when both are written, the export comes first.
        file: $ => seq(
            optional(field("export", $.export)),
            optional(field("import", $.import)),
            repeat(field("item", choice($.binding, $.impl_binding))),
        ),

        //
        // Modules
        //

        export: $ => seq("export", "{", comma(field("name", $.name)), "}"),

        // `import { geo.points { Point } }` reads geo/points.volute and
        // brings in `Point`. A module written alone, `geo.points`, is
        // brought in under its last name: `points.Point`.
        import: $ => seq("import", "{", repeat(field("group", $.import_group)), "}"),
        import_group: $ => seq(
            optional(field("cfg", $.cfg_list)),
            field("module", $.module_path),
            optional(field("names", $.import_names)),
        ),
        import_names: $ => seq("{", comma(field("name", $.name)), "}"),
        module_path: $ => sep1($.name, "."),

        //
        // Bindings
        //

        // `name = value;` is the one binding form: a function, a type and a
        // typeclass are all values. `derive(Eq)` in front asks for the
        // instances a typeclass can write itself, from the fields or cases
        // of the struct or enum that the value is.
        binding: $ => seq(
            optional(field("cfg", $.cfg_list)),
            repeat(field("derive", $.derive_attribute)),
            field("name", $.name),
            $._definition,
            ";",
        ),

        // `impl _ = value;` offers a value to instance search everywhere;
        // `impl name = value;` offers it where `name` is in scope.
        impl_binding: $ => seq(
            optional(field("cfg", $.cfg_list)),
            "impl",
            field("name", choice($.name, $.hole)),
            $._definition,
            ";",
        ),

        // `= value`, or a function's packs and result type before `= body`:
        // `fibonacci (n: i32) i32 = ...` is `fibonacci = lambda (n: i32) i32 => ...`.
        _definition: $ => choice(
            seq("=", field("value", $._expr)),
            field("value", $.function_definition),
        ),

        function_definition: $ => seq(
            $._packs,
            optional(field("result", $._type)),
            "=",
            field("body", $._expr),
        ),

        derive_attribute: $ => seq(
            "derive",
            "(",
            comma1(field("class", $.name)),
            ")",
        ),

        // `cfg(os = linux, arch = x86_64)` selects a binding for matching builds.
        cfg_list: $ => repeat1($.cfg_attribute),

        cfg_attribute: $ => seq(
            "cfg",
            "(",
            comma1(field("predicate", $.cfg_predicate)),
            ")",
        ),

        cfg_predicate: $ => seq(
            field("key", $.name),
            "=",
            field("value", $.name),
        ),

        //
        // Expressions, loosest first
        //
        // Precedence is the shape of the rules: a ladder of tiers (like ANSI C's
        // yacc grammar), each an expression of the tier just tighter or one of
        // its own forms. `tier` writes a binary tier. A function, a function
        // type, an `if` and an extern run as far right as they can, so none is
        // an operand of an operator.
        //

        _expr: $ => choice($._or_expr, $._open_expr),

        _open_expr: $ => choice(
            $.lambda_expr,
            $.fn_expr,
            $.if_expr,
            $.extern_expr,
            $.extern_struct_expr,
            $.intrinsic_expr,
        ),

        // `lambda [T: Type] (x: T) {Display(T)} Text => display(x)`: a square pack's
        // arguments are inferred while compiling, a round pack's are written at
        // the call, and a curly pack's are resolved from scope by `impl` search.
        // The result type may be left out.
        lambda_expr: $ => seq(
            "lambda",
            $._packs,
            optional(field("result", $._type)),
            "=>",
            field("body", $._expr),
        ),

        // `Fn (T, T) {Eq(T)} bool` or `Fn (n: usize, T) Arr(T, n)`: the type of a function.
        fn_expr: $ => seq(
            "Fn",
            $._fn_packs,
            field("result", $._type),
        ),

        _fn_packs: $ => choice(
            prec.right(seq(
                field("square", $.square_pack),
                optional(field("round", alias($.fn_round_pack, $.round_pack))),
                optional(field("curly", $.curly_pack)),
            )),
            prec.right(seq(
                field("round", alias($.fn_round_pack, $.round_pack)),
                optional(field("curly", $.curly_pack)),
            )),
        ),

        fn_round_pack: $ => seq("(", comma(field("param", alias($.fn_param, $.param))), ")"),

        // `(n: usize, T)` or `(Fn (A) B, A)`: an optional parameter name, or a
        // type expression without top-level `x:f(a)` so `name:` stays LR(1).
        fn_param: $ => choice(
            seq(
                field("name", choice($.name, $.hole)),
                ":",
                field("type", $._expr),
            ),
            field("type", $._param_type),
        ),

        _param_type: $ => choice(
            $.fn_expr,
            $.if_expr,
            $._param_atom,
        ),
        _param_atom: $ => choice(
            $.name_expr,
            $.block_expr,
            $.struct_expr,
            $.enum_expr,
            $.match_expr,
            alias($.param_call_expr, $.call_expr),
            alias($.param_field_expr, $.field_expr),
            alias($.param_index_expr, $.index_expr),
        ),
        param_call_expr: $ => seq(
            field("function", $._param_atom),
            field("arguments", $.argument_list),
        ),
        param_field_expr: $ => seq(
            field("receiver", $._param_atom),
            ".",
            field("member", $.name),
        ),
        param_index_expr: $ => seq(
            field("receiver", $._param_atom),
            "[",
            field("index", $._expr),
            "]",
        ),

        _packs: $ => choice(
            prec.right(seq(
                field("square", $.square_pack),
                optional(field("round", $.round_pack)),
                optional(field("curly", $.curly_pack)),
            )),
            prec.right(seq(
                field("round", $.round_pack),
                optional(field("curly", $.curly_pack)),
            )),
        ),

        square_pack: $ => seq("[", comma1(field("param", $.param)), "]"),
        round_pack: $ => seq("(", comma(field("param", $.param)), ")"),
        curly_pack: $ => seq("{", comma1(field("param", $.curly_param)), "}"),

        param: $ => seq(
            field("name", choice($.name, $.hole)),
            optional(seq(":", field("type", $._expr))),
        ),

        // `{d: Display(T), Log}` or `{E | IO}`: an optional second-class name,
        // or a context type expression without `x:f(a)` so `name:` stays LR(1).
        curly_param: $ => choice(
            seq(
                field("name", choice($.name, $.hole)),
                ":",
                field("type", $._expr),
            ),
            field("type", $._context_expr),
        ),

        _context_expr: $ => choice($._context_atom, alias($.context_or_expr, $.binary_expr)),
        context_or_expr: $ => prec.left(seq(
            field("left", $._context_expr),
            field("operator", "|"),
            field("right", $._context_atom),
        )),
        _context_atom: $ => choice(
            $.name_expr,
            $.block_expr,
            alias($.context_call_expr, $.call_expr),
            alias($.context_field_expr, $.field_expr),
        ),
        context_call_expr: $ => seq(
            field("function", $._context_atom),
            field("arguments", $.argument_list),
        ),
        context_field_expr: $ => seq(
            field("receiver", $._context_atom),
            ".",
            field("member", $.name),
        ),

        // What follows a pack as a result type: a function type or a postfix
        // expression (no infix operators), so that `=>`, `,` or `from` ends it.
        _type: $ => choice($.fn_expr, $._postfix_expr),

        if_expr: $ => seq(
            "if",
            "(",
            field("condition", $._expr),
            ")",
            field("consequence", $._expr),
            "else",
            field("alternative", $._expr),
        ),

        // A function the host supplies, imported under its link name.
        extern_expr: $ => seq(
            "extern",
            field("type", $._type),
            "from",
            field("link_name", $.string_literal),
        ),

        // A function the compiler supplies (standard library only).
        intrinsic_expr: $ => seq(
            "intrinsic",
            field("type", $._type),
            "from",
            field("link_name", $.string_literal),
        ),

        // `&`, `^`, and `|` bind tighter than comparisons, so `x & 1 == 0`
        // and `a | b == c` group the bitwise operation first.
        ...tier("or", "or", "and"),
        ...tier("and", "and", "equality"),
        ...tier("equality", choice("==", "!="), "relational"),
        ...tier("relational", choice("<", "<=", ">", ">="), "bit_or"),
        ...tier("bit_or", "|", "bit_xor"),
        ...tier("bit_xor", "^", "bit_and"),
        ...tier("bit_and", "&", "shift"),
        ...tier("shift", choice("<<", ">>"), "additive"),
        ...tier("additive", choice("+", "-"), "multiplicative"),
        ...tier("multiplicative", choice("*", "/", "%"), "unary"),

        _unary_expr: $ => choice($._postfix_expr, $.unary_expr, $.await_expr),
        unary_expr: $ => seq(
            field("operator", choice("-", "!", "~")),
            field("operand", $._unary_expr),
        ),

        // `await f(x)` suspends the running task and calls `f(x, k)` with
        // the task's continuation `k`.
        await_expr: $ => seq(
            "await",
            field("call", choice($.call_expr, $.colon_call_expr)),
        ),

        _postfix_expr: $ => choice(
            $.int_expr,
            $.float_expr,
            $.string_expr,
            $.bool_expr,
            $.name_expr,
            $.array_expr,
            $.block_expr,
            $.struct_expr,
            $.enum_expr,
            $.match_expr,
            $.fmt_expr,
            $.include_str_expr,
            $.include_bytes_expr,
            $.call_expr,
            $.colon_call_expr,
            $.field_expr,
            $.index_expr,
            $.construction_expr,
        ),

        call_expr: $ => seq(
            field("function", $._postfix_expr),
            field("arguments", $.argument_list),
        ),

        // `x:f(a)` is `f(x, a)`, with `f` a name in scope.
        colon_call_expr: $ => seq(
            field("receiver", $._postfix_expr),
            ":",
            field("function", $.name),
            field("arguments", $.argument_list),
        ),

        field_expr: $ => seq(
            field("receiver", $._postfix_expr),
            ".",
            field("member", $.name),
        ),

        index_expr: $ => seq(
            field("receiver", $._postfix_expr),
            "[",
            field("index", $._expr),
            "]",
        ),

        // `Vec2 { x = 1.0, y = 2.0 }` and `Shape.Circle { radius = 2.0 }`:
        // a struct or a case, named and then filled in.
        construction_expr: $ => seq(
            field("type", $._postfix_expr),
            "{",
            comma(field("field", $.field_init)),
            "}",
        ),

        field_init: $ => seq(
            field("name", $.name),
            $._definition,
        ),

        // `struct { x: f32, y: f32 }` is a type. A field marked `impl` holds
        // an instance: search looks inside it, and fills it when a
        // construction leaves it out.
        struct_expr: $ => seq("struct", "{", comma(field("field", $.field_decl)), "}"),

        // `enum { Red, Rgb { r: u8, g: u8, b: u8 } }`: a case holds its
        // values as named fields, and one with none has no braces.
        enum_expr: $ => seq("enum", "{", comma(field("case", $.case_decl)), "}"),

        case_decl: $ => seq(
            field("name", $.name),
            optional(seq("{", comma1(field("field", $.field_decl)), "}")),
        ),

        field_decl: $ => seq(
            optional(field("impl", "impl")),
            field("name", $.name),
            ":",
            field("type", $._expr),
        ),

        // An opaque handle that the host owns.
        extern_struct_expr: _ => seq("extern", "struct"),

        // The subject is in parentheses, or `match x {` would read as a
        // construction of `x`.
        match_expr: $ => seq(
            "match",
            "(",
            field("subject", $._expr),
            ")",
            "{",
            comma(field("arm", $.match_arm)),
            "}",
        ),

        match_arm: $ => seq(
            field("pattern", $._pattern),
            "=>",
            field("body", $._expr),
        ),

        // A bare name binds. A struct or a case is named as in an
        // expression: `Point { x, y = 0 }`, `List(i64).Cons { head, tail }`.
        _pattern: $ => choice(
            $.hole,
            $.bind_pattern,
            $.literal_pattern,
            $.path_pattern,
        ),

        bind_pattern: $ => field("name", $.name),

        literal_pattern: $ => choice(
            seq(optional(field("negative", "-")), field("value", choice($.int_literal, $.float_literal))),
            field("value", choice($.string_literal, "true", "false")),
            seq("(", ")"),
        ),

        // A case alone, `Color.Rgb`, matches whatever its fields hold.
        path_pattern: $ => choice(
            seq(
                field("type", $._path),
                optional(seq("{", comma(field("field", $.field_pattern)), "}")),
            ),
            seq(
                field("type", $.name_expr),
                "{",
                comma(field("field", $.field_pattern)),
                "}",
            ),
        ),

        _path: $ => choice(
            alias($._path_field, $.field_expr),
            alias($._path_call, $.call_expr),
        ),

        _path_base: $ => choice($.name_expr, $._path),

        _path_field: $ => seq(
            field("receiver", $._path_base),
            ".",
            field("member", $.name),
        ),

        _path_call: $ => seq(
            field("function", $._path_base),
            field("arguments", $.argument_list),
        ),

        // `x` alone binds the field to its own name.
        field_pattern: $ => seq(
            field("name", $.name),
            optional(seq("=", field("pattern", $._pattern))),
        ),

        // Parentheses make a block: bindings and expressions run in order,
        // each ended by `;`, and the block is its last expression. An empty
        // pair, or a block that ends in `;`, is the unit value. A value
        // binding sees only the names before it; a function definition also
        // sees itself, so it may call itself.
        block_expr: $ => seq(
            "(",
            repeat(field("statement", choice($.local_binding, $.local_impl_binding, $.discard))),
            optional(field("result", $._expr)),
            ")",
        ),

        local_binding: $ => seq(
            field("name", choice($.name, $.hole)),
            $._definition,
            ";",
        ),

        local_impl_binding: $ => seq(
            "impl",
            field("name", choice($.name, $.hole)),
            $._definition,
            ";",
        ),

        discard: $ => seq(field("value", $._expr), ";"),

        bool_expr: _ => field("value", choice("true", "false")),
        int_expr: $ => field("value", $.int_literal),
        float_expr: $ => field("value", $.float_literal),
        string_expr: $ => field("value", $.string_literal),
        name_expr: $ => field("name", $.name),

        array_expr: $ => seq("[", comma(field("element", $._expr)), "]"),

        // `fmt("first {}, total {}\n", first, total)`: the format's text with
        // each value in place of its `{}`. The format is a literal, so its
        // holes are counted when the program is compiled.
        fmt_expr: $ => seq(
            "fmt",
            "(",
            field("format", $.string_literal),
            repeat(seq(",", field("argument", $._expr))),
            optional(field("trailing_comma", ",")),
            ")",
        ),

        // `include_str("shader.wgsl")`: the UTF-8 text of a file relative to
        // the including source file, loaded when the program is compiled.
        include_str_expr: $ => seq(
            "include_str",
            "(",
            field("path", $.string_literal),
            optional(field("trailing_comma", ",")),
            ")",
        ),

        // `include_bytes("kernel.spv")`: the bytes of a file, found and
        // loaded as `include_str` finds and loads its text.
        include_bytes_expr: $ => seq(
            "include_bytes",
            "(",
            field("path", $.string_literal),
            optional(field("trailing_comma", ",")),
            ")",
        ),

        argument_list: $ => seq("(", comma(field("argument", $._expr)), ")"),

        //
        // Terminals
        //

        // `_` alone is a hole; any other identifier starting with a letter or
        // `_` is a name.
        name: _ => /([a-zA-Z]|_[a-zA-Z0-9_])[a-zA-Z0-9_]*/,
        hole: _ => "_",

        int_literal: _ => /[0-9]+/,
        float_literal: _ => token(choice(
            /[0-9]+\.[0-9]+([eE][+-]?[0-9]+)?/,
            /[0-9]+[eE][+-]?[0-9]+/,
        )),

        string_literal: _ => token(seq(
            '"',
            repeat(choice(/[^"\\\r\n]/, /\\[^\r\n]/)),
            '"',
        )),

        comment: _ => token(seq("#", /[^\r\n]*/)),
    },
});

/** @param {RuleOrLiteral} rule */
function comma(rule) {
    return optional(comma1(rule));
}

/**
 * A binary tier of the expression ladder, as LALRPOP would write the macro
 * `Tier<Op, Tighter>`: `_<name>_expr` is an expression of the tier `tighter`
 * or the operation `_<name>_operation`, shown as `binary_expr`. The
 * operation's left operand is the tier itself, so it is left-associative.
 *
 * @param {string} name
 * @param {RuleOrLiteral} operator
 * @param {string} tighter
 */
function tier(name, operator, tighter) {
    return {
        [`_${name}_expr`]: (/** @type {any} */ $) => choice(
            $[`_${tighter}_expr`],
            alias($[`_${name}_operation`], $.binary_expr),
        ),
        [`_${name}_operation`]: (/** @type {any} */ $) => seq(
            field("left", $[`_${name}_expr`]),
            field("operator", operator),
            field("right", $[`_${tighter}_expr`]),
        ),
    };
}

/**
 * @param {RuleOrLiteral} rule
 * @param {string} separator
 */
function sep1(rule, separator) {
    return seq(rule, repeat(seq(separator, rule)));
}

/** @param {RuleOrLiteral} rule */
function comma1(rule) {
    return seq(
        rule,
        repeat(seq(",", rule)),
        optional(field("trailing_comma", ",")),
    );
}
