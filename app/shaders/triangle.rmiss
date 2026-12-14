#version 460
#extension GL_EXT_ray_tracing : require

layout(location = 0) rayPayloadInEXT vec2 color;

void main() {
    color = vec2(0, 1);
}
