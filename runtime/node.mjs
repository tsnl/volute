// The modules that a program imports, as Node supplies them.
export const hosts = (memory) => ({
  host: {
    // Node may write the bytes later, when the memory may hold others, so it is given a copy.
    put: (address, length) => process.stdout.write(memory.bytes(address, length).slice()),
  },
});
