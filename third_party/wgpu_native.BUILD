load("@rules_cc//cc:defs.bzl", "cc_library")

cc_library(
    name = "wgpu_native",
    srcs = select({
        "@platforms//os:macos": ["lib/libwgpu_native.dylib"],
        "//conditions:default": ["lib/libwgpu_native.so"],
    }),
    hdrs = glob(["include/webgpu/*.h"]),
    includes = ["include"],
    visibility = ["//visibility:public"],
)
