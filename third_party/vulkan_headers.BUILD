load("@rules_cc//cc:defs.bzl", "cc_library")

# The registry that Vulkan is specified in, which packages/vulkan is written from.
exports_files(["registry/vk.xml"])

cc_library(
    name = "vulkan_headers",
    hdrs = glob([
        "include/vulkan/*.h",
        "include/vk_video/*.h",
    ]),
    includes = ["include"],
    visibility = ["//visibility:public"],
)
