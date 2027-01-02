// The compiler has the engine make each text of the program, as an import from "volute" that is named for what it says.
const options = { importedStringConstants: "volute" };

export async function run(bytes, hosts) {
  const { instance } = await WebAssembly.instantiate(bytes, hosts, options);
  return instance.exports.main();
}
