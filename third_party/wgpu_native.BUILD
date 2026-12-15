load("@rules_cc//cc:defs.bzl", "cc_library")

cc_library(
    name = "wgpu_native",
    srcs = select({
        "@platforms//os:macos": ["lib/libwgpu_native.dylib"],
        "@platforms//os:windows": ["lib/libwgpu_native.dll.a"],
        "//conditions:default": ["lib/libwgpu_native.so"],
    }),
    hdrs = glob(["include/webgpu/*.h"]),
    data = select({
        "@platforms//os:windows": ["lib/wgpu_native.dll"],
        "//conditions:default": [],
    }),
    includes = ["include"],
    visibility = ["//visibility:public"],
)
