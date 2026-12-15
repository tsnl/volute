load("@rules_cc//cc:defs.bzl", "cc_library")

cc_library(
    name = "volk",
    srcs = ["volk.c"],
    hdrs = ["volk.h"],
    includes = ["."],
    linkopts = select({
        "@platforms//os:linux": ["-ldl"],
        "//conditions:default": [],
    }),
    visibility = ["//visibility:public"],
    deps = ["@vulkan_headers"],
)
