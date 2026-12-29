export async function run(bytes) {
  const { instance } = await WebAssembly.instantiate(bytes);
  return instance.exports.main();
}
