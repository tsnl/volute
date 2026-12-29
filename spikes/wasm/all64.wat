;; wat2wasm --enable-memory64 --enable-tail-call --enable-threads all64.wat, then node all64_node.mjs (wabt 1.0.41).
(module
  (import "m" "make" (func $make (param f64) (result externref)))
  (import "m" "read" (func $read (param externref) (result i32)))
  (import "m" "dispose" (func $dispose (param externref)))
  (memory (export "memory") i64 2)
  (table $handles 0 externref)
  (global $spare (mut i64) (i64.const 0)) (global $next (mut i64) (i64.const 1024))
  ;; A box in memory for a JavaScript object: its count, then its slot in the table. A spare box keeps its slot.
  (func $hold (param $object externref) (result i64) (local $box i64)
    global.get $spare i64.eqz
    if
      global.get $next local.tee $box i64.const 16 i64.add global.set $next
      local.get $box ref.null extern i32.const 1 table.grow $handles i32.store offset=8
    else
      global.get $spare local.tee $box i64.load global.set $spare
    end
    local.get $box i32.load offset=8 local.get $object table.set $handles
    local.get $box i64.const 1 i64.atomic.store
    local.get $box)
  (func $retain (param $box i64) local.get $box i64.const 1 i64.atomic.rmw.add drop)
  ;; The last holder lets go of the object, and calls nothing: a drop has no effect that can be seen.
  (func $drop (param $box i64) 
    local.get $box i64.const 1 i64.atomic.rmw.sub i64.const 1 i64.ne if return end
    local.get $box i32.load offset=8 ref.null extern table.set $handles
    local.get $box global.get $spare i64.store local.get $box global.set $spare)
  (func (export "use") (param $n i32) (result i32) (local $box i64) (local $sum i32)
    loop
      local.get $n f64.convert_i32_u call $make call $hold local.tee $box call $retain
      local.get $box call $drop
      local.get $box i32.load offset=8 table.get $handles call $read local.get $sum i32.add local.set $sum
      ;; What the program itself writes, as any other call: `destroy_buffer(buffer)`.
      local.get $box i32.load offset=8 table.get $handles call $dispose
      local.get $box call $drop
      local.get $n i32.const 1 i32.sub local.tee $n br_if 0
    end local.get $sum)
  (func (export "slots") (result i32) table.size $handles)
  (func $one (param $n i64) (param $s i64) (result i64 i64)
    local.get $n i64.eqz if local.get $s local.get $n return end
    local.get $n i64.const 1 i64.sub local.get $s f64.const 0.5 i32.const 7 return_call $two)
  (func $two (param $n i64) (param $s i64) (param $f f64) (param $i i32) (result i64 i64)
    i64.const 64 local.get $s i64.store i64.const 128 i64.const 64 i64.const 8 memory.copy
    local.get $n i64.const 128 i64.load local.get $i i64.extend_i32_u i64.add return_call $one)
  (func (export "rounds") (param $n f64) (result f64) local.get $n i64.trunc_sat_f64_u i64.const 0 call $one drop f64.convert_i64_u))
