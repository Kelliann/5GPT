import { readFile, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const packages = [
  {
    name: "@earendil-works/pi-mcp",
    relativePath: ["dist", "transports", "stdio.js"],
    replacements: [
      ['import crossSpawn from "cross-spawn";\n', ""],
      [
        "const child = crossSpawn(this.options.command, this.options.args ?? [], {",
        "const child = spawn(this.options.command, this.options.args ?? [], {",
      ],
    ],
  },
  {
    name: "@earendil-works/pi-coding-agent",
    relativePath: ["dist", "utils", "child-process.js"],
    replacements: [
      ['import crossSpawn from "cross-spawn";\n', ""],
      [
        "return process.platform === \"win32\" ? crossSpawn(command, args, options) : nodeSpawn(command, args, options);",
        "return nodeSpawn(command, args, options);",
      ],
      [
        "return process.platform === \"win32\"\n        ? crossSpawn.sync(command, args, options)\n        : nodeSpawnSync(command, args, options);",
        "return nodeSpawnSync(command, args, options);",
      ],
    ],
  },
];

for (const item of packages) {
  const packageRoot = dirname(dirname(fileURLToPath(import.meta.resolve(item.name))));
  const metadata = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"));
  if (metadata.version !== "1.7.0") {
    throw new Error(`Unexpected ${item.name} version ${metadata.version}; review its spawn usage before installing.`);
  }
  const file = join(packageRoot, ...item.relativePath);
  let source = await readFile(file, "utf8");
  for (const [before, after] of item.replacements) {
    if (source.includes(before)) source = source.replace(before, after);
    else if (!source.includes(after)) throw new Error(`${item.name} does not match the reviewed spawn patch.`);
  }
  await writeFile(file, source, "utf8");
}
