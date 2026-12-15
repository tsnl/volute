/* The extern of spirv_check.volute: SPIRV-Tools' validator, for Vulkan 1.3
   with scalar block layout. */

#include <string.h>

#include "spirv-tools/libspirv.h"
#include "volute_runtime.h"

void volute_spirv_check__spirv_check(VoluteUnitOrText *out, const VoluteSpan *words) {
    spv_context context = spvContextCreate(SPV_ENV_VULKAN_1_3);
    spv_validator_options options = spvValidatorOptionsCreate();
    spvValidatorOptionsSetScalarBlockLayout(options, true);
    spv_const_binary_t binary = { (const uint32_t *)words->data, words->len };
    spv_diagnostic diagnostic = NULL;
    out->tag = VOLUTE_OK;
    if (spvValidateWithOptions(context, options, &binary, &diagnostic) != SPV_SUCCESS) {
        size_t length = strlen(diagnostic->error);
        out->err.tag = VOLUTE_ERR;
        memcpy(volute_alloc_span(&out->err.error, length, 1, "Span(u8)"), diagnostic->error, length);
    }
    spvDiagnosticDestroy(diagnostic);
    spvValidatorOptionsDestroy(options);
    spvContextDestroy(context);
}
