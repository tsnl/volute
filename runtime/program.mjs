export async function run(bytes, hosts) {
  const memory = new Memory();
  const { instance } = await WebAssembly.instantiate(bytes, hosts(memory));
  memory.exports = instance.exports;
  return instance.exports.main();
}

// A text crosses as three numbers: the address of its bytes, how many they are, and the address of their block.
class Memory {
  // A view does not outlive the next growth of the memory, so each is made when it is asked for.
  bytes(address, length) {
    return new Uint8Array(this.exports.memory.buffer, address, length);
  }
}
