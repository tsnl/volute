/**
 * @file Volute grammar for tree-sitter
 * @author Nikhil Idiculla <nikhil.idiculla@gmail.com>
 * @license Apache-2.0
 */

/// <reference types="tree-sitter-cli/dsl" />
// @ts-check

export default grammar({
    name: "volute",

    extras: $ => [/\s/, $.comment],

    word: $ => $.name,

    reserved: {
        global: _ => [
            "enum", "impl", "using", "import", "match", "and", "or", "if", "else",
            "true", "false", "extern", "struct", "from", "lambda", "Fn",
        ],
    },

    rules: {
        file: $ => seq(
            optional(field("import", $.import)),
            repeat(field("item", choice($.binding, $.impl_binding))),
        ),

        //
        // Modules
        //

        import: $ => seq("import", "{", comma1(field("module", $.module_path)), "}"),
        module_path: $ => sep1($.name, "."),

        //
        // Bindings
        //

        binding: $ => seq(
            field("name", $.name),
            choice(
                seq(optional(seq(":", field("type", $._type))), ":=", field("value", $._item_value)),
                field("value", $.function_definition),
            ),
            ";",
        ),

        impl_binding: $ => seq(
            "impl",
            field("name", $.name),
            choice(
                seq(":", field("type", $._type)),
                seq(field("inferred", $.inferred_pack), field("type", $._type)),
            ),
            ":=",
            field("value", $._expr),
            ";",
        ),

        // A struct type, an enum and an extern are written only here.
        _item_value: $ => choice($._expr, $._type_body, $.extern_expr, $.extern_struct_expr),
        _type_body: $ => choice($.struct_expr, $.enum_expr),

        function_definition: $ => seq(
            field("round", alias($.typed_round_pack, $.round_pack)),
            optional(field("handlers", $.handler_pack)),
            optional(field("inferred", $.inferred_pack)),
            field("result", $._type),
            ":=",
            field("body", choice($._expr, $._type_body)),
        ),

        //
        // Packs
        //

        typed_round_pack: $ => seq("(", comma(field("param", alias($.typed_param, $.param))), ")"),
        round_pack: $ => seq("(", comma(field("param", $.param)), ")"),
        fn_round_pack: $ => seq("(", comma(field("param", alias($.fn_param, $.param))), ")"),

        inferred_pack: $ => seq("{", comma1(field("param", alias($.typed_param, $.param))), "}"),

        handler_pack: $ => seq("[", comma1(field("param", $.handler_param)), "]"),
        lambda_handler_pack: $ => seq("[", comma1(field("param", alias($.lambda_handler_param, $.handler_param))), "]"),
        fn_handler_pack: $ => seq("[", comma1(field("param", alias($.fn_handler_param, $.handler_param))), "]"),

        typed_param: $ => seq(field("name", choice($.name, $.hole)), ":", field("type", $._expr)),

        param: $ => seq(
            field("name", choice($.name, $.hole)),
            optional(seq(":", field("type", $._expr))),
        ),

        fn_param: $ => choice(
            seq(field("name", choice($.name, $.hole)), ":", field("type", $._expr)),
            field("type", $._expr),
        ),

        handler_param: $ => choice(
            seq(field("name", choice($.name, $.hole)), ":", field("type", $._expr)),
            $._spread,
        ),
        lambda_handler_param: $ => choice(
            seq(field("name", choice($.name, $.hole)), optional(seq(":", field("type", $._expr)))),
            $._spread,
        ),
        fn_handler_param: $ => choice(
            field("type", $._expr),
            $._spread,
        ),
        _spread: $ => seq(field("spread", $.name), "..."),

        //
        // Expressions, loosest first
        //

        _expr: $ => choice($._or_expr, $._open_expr),

        _open_expr: $ => choice(
            $.lambda_expr,
            $.fn_expr,
            $.if_expr,
            $.record_expr,
            $.array_expr,
        ),

        lambda_expr: $ => seq(
            "lambda",
            field("round", $.round_pack),
            optional(field("handlers", alias($.lambda_handler_pack, $.handler_pack))),
            "=>",
            field("body", $._expr),
        ),

        fn_expr: $ => seq(
            "Fn",
            field("round", alias($.fn_round_pack, $.round_pack)),
            optional(field("handlers", alias($.fn_handler_pack, $.handler_pack))),
            optional(field("inferred", $.inferred_pack)),
            field("result", $._type),
        ),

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

        extern_expr: $ => seq(
            "extern",
            field("type", $._type),
            "from",
            field("module", $.string_literal),
            field("name", $.string_literal),
        ),

        extern_struct_expr: _ => seq("extern", "struct"),

        ...tier("or", "or", "and"),
        ...tier("and", "and", "sameness"),
        ...tier("sameness", "=", "equality"),
        ...tier("equality", choice("==", "!="), "relational"),
        ...tier("relational", choice("<", "<=", ">", ">="), "bit_or"),
        ...tier("bit_or", "|", "bit_xor"),
        ...tier("bit_xor", "^", "bit_and"),
        ...tier("bit_and", "&", "shift"),
        ...tier("shift", choice("<<", ">>"), "additive"),
        ...tier("additive", choice("+", "-"), "multiplicative"),
        ...tier("multiplicative", choice("*", "/", "%"), "unary"),

        _unary_expr: $ => choice($._postfix_expr, $.unary_expr),
        unary_expr: $ => seq(
            field("operator", choice("-", "!", "~")),
            field("operand", $._unary_expr),
        ),

        _postfix_expr: $ => choice(
            $.int_expr,
            $.float_expr,
            $.string_expr,
            $.bool_expr,
            $.name_expr,
            $.block_expr,
            $.match_expr,
            $.call_expr,
            $.field_expr,
            $.construction_expr,
        ),

        call_expr: $ => seq(
            field("function", $._postfix_expr),
            field("arguments", $.argument_list),
        ),

        field_expr: $ => seq(
            field("receiver", $._postfix_expr),
            ".",
            field("member", $.name),
        ),

        // `Vec2 { x := 1.0, y := 2.0 }`, `Shape.Circle { radius := 2.0 }`.
        construction_expr: $ => seq(
            field("type", choice($.name_expr, $.field_expr)),
            "{",
            comma1(field("field", $.field_init)),
            "}",
        ),

        // `{ x := 1.0, y := 2.0 }`: a construction whose type is expected.
        record_expr: $ => seq("{", comma1(field("field", $.field_init)), "}"),

        field_init: $ => seq(
            field("name", $.name),
            choice(
                seq(":=", field("value", $._expr)),
                field("value", $.field_function),
            ),
        ),

        // `area (it) := it.side * it.side`: a lambda without the words.
        field_function: $ => seq(
            field("round", $.round_pack),
            optional(field("handlers", alias($.lambda_handler_pack, $.handler_pack))),
            ":=",
            field("body", $._expr),
        ),

        struct_expr: $ => seq("{", comma1(field("field", $.field_decl)), "}"),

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

        match_expr: $ => seq(
            "match",
            "(",
            field("subject", $._expr),
            ")",
            "{",
            repeat(seq(field("arm", $.match_arm), ";")),
            "}",
        ),

        match_arm: $ => seq(
            field("pattern", choice($.hole, $.case_pattern)),
            "=>",
            field("body", $._expr),
        ),

        case_pattern: $ => seq(
            field("case", $.path),
            optional(seq("{", comma1(field("field", $.field_pattern)), "}")),
        ),

        path: $ => seq($.name, ".", sep1($.name, ".")),

        field_pattern: $ => seq(
            field("name", $.name),
            optional(seq(":=", field("binding", $.name))),
        ),

        block_expr: $ => seq(
            "(",
            repeat(field("statement", choice($.local_binding, $.using_binding, $.discard))),
            optional(field("result", $._expr)),
            ")",
        ),

        local_binding: $ => seq(
            choice(
                seq(field("name", $.name), optional(seq(":", field("type", $._type)))),
                seq(field("name", $.hole), ":", field("type", $._type)),
            ),
            ":=",
            field("value", $._expr),
            ";",
        ),

        using_binding: $ => seq(
            "using",
            field("name", choice($.name, $.hole)),
            optional(seq(":", field("type", $._type))),
            ":=",
            field("value", $._expr),
            ";",
        ),

        discard: $ => seq(field("value", $._expr), ";"),

        bool_expr: _ => field("value", choice("true", "false")),
        int_expr: $ => field("value", $.int_literal),
        float_expr: $ => field("value", $.float_literal),
        string_expr: $ => field("value", $.string_literal),
        name_expr: $ => field("name", $.name),

        array_expr: $ => seq("[", comma(field("element", $._expr)), "]"),

        argument_list: $ => seq("(", comma(field("argument", $._expr)), ")"),

        //
        // Terminals
        //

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

/** @param {RuleOrLiteral} rule */
function comma1(rule) {
    return sep1(rule, ",");
}

/**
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
