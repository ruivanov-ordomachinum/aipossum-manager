# Demo without a server

The real dashboard (`ui/src`) with a fake API (`mock.ts`): two DGX Spark nodes, six models, gateway keys, benchmark
history and alerts, all made up and kept in the browser tab. Starting a model, chatting, running a benchmark or
publishing to the gateway behave like the real thing; actions that would change a real node (delete, network, update)
answer "needs a real installation".

```bash
cd ui && npm run demo          # dev server
cd ui && npm run build:demo    # static files in ui/dist-demo (relative paths, fits GitHub Pages)
```

When an API response changes shape, update `mock.ts` so the demo keeps rendering. Unknown requests are logged in the
console as `[demo] no mock for …`.

In the public repository `.github/workflows/pages.yml` builds this on every push to main that touches `ui/` and
publishes it to GitHub Pages (https://ruivanov-ordomachinum.github.io/aipossum-manager/). The workflow does nothing
in other repositories.
