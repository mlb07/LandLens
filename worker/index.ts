interface AssetFetcher {
  fetch(request: Request): Promise<Response>
}

interface Env {
  ASSETS: AssetFetcher
}

// Static assets are served before this worker. The fallback keeps non-
// navigation requests on the same asset path while Cloudflare's SPA routing
// handles browser navigation through index.html.
export default {
  fetch(request: Request, env: Env): Promise<Response> {
    return env.ASSETS.fetch(request)
  },
}
