/** @type {import('next').NextConfig} */
const config = {
  output: 'export',
  poweredByHeader: false,
  devIndicators: false,
  reactStrictMode: true,
  // Verification must never overwrite the export served by a running workspace.
  ...(process.env.FDG_VERIFY_BUILD === '1' ? { distDir: 'out-verify' } : {}),
}
export default config
