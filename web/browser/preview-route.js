/** Identify isolated Specter PR previews, including immutable build-attempt URLs and older preview routes. */
export function isIsolatedPreviewRoute(pathname) {
  return /(?:^|\/)pr\/[1-9]\d*\/(?:[a-f0-9]{40}(?:-[1-9]\d*-[1-9]\d*)?\/)?$/.test(pathname);
}
