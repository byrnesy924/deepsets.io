// Copy the exported graph into public/ so the Vite dev server can serve it. Cross-platform.
//   1. data/processed/web/graph.v1.json      -> /data/graph.v1.json   (default; `npm run dev`)
//   2. data/processed/publish/public/graph/  -> /graph/v1/latest.json + versions, if something
//      has been published locally; same paths as CloudFront (`npm run dev -- --mode published`)
// Produce them first, from the repo root:
//   uv run python -m src.refresh_web_graph        (or src.export_web_graph, then src.publish_graph)
import { copyFileSync, cpSync, existsSync, mkdirSync, rmSync, statSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const src = resolve(here, '../../data/processed/web/graph.v1.json');
const dest = resolve(here, '../public/data/graph.v1.json');
// The artist sets (src/web_sets.py), when the export wrote them; next to the graph, as published.
const setsSrc = resolve(here, '../../data/processed/web/graph.v1.sets.json');
const setsDest = resolve(here, '../public/data/graph.v1.sets.json');
const publishedSrc = resolve(here, '../../data/processed/publish/public/graph');
const publishedDest = resolve(here, '../public/graph');

if (!existsSync(src)) {
  console.error(`Missing ${src}\nRun from the repo root: uv run python -m src.export_web_graph`);
  process.exit(1);
}
mkdirSync(dirname(dest), { recursive: true });
copyFileSync(src, dest);
console.log(`Copied graph (${(statSync(dest).size / 1e6).toFixed(2)} MB) -> ${dest}`);
if (existsSync(setsSrc)) {
  copyFileSync(setsSrc, setsDest);
  console.log(
    `Copied artist sets (${(statSync(setsDest).size / 1e6).toFixed(2)} MB) -> ${setsDest}`,
  );
} else {
  rmSync(setsDest, { force: true }); // never pair a graph with another export's sets
}

if (existsSync(publishedSrc)) {
  rmSync(publishedDest, { recursive: true, force: true }); // drop versions retention deleted
  cpSync(publishedSrc, publishedDest, { recursive: true });
  console.log(`Copied published graphs -> ${publishedDest} (npm run dev -- --mode published)`);
} else {
  console.log('Nothing published locally yet (uv run python -m src.publish_graph publish).');
}
