// `live` is how many blocks of memory are still held when `main` has returned.
export async function run(bytes, hosts) {
  const memory = new Memory();
  const { instance } = await WebAssembly.instantiate(bytes, hosts(memory));
  memory.exports = instance.exports;
  const result = instance.exports.main();
  return { result, live: instance.exports.live.value };
}

// A text crosses as three numbers: the address of its bytes, how many they are, and the address of their block.
class Memory {
  // A view does not outlive the next growth of the memory, so each is made when it is asked for.
  bytes(address, length) {
    return new Uint8Array(this.exports.memory.buffer, address, length);
  }
}
