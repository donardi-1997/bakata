const slugs = new Set([
  'qa-organizador-sintetico',
  'qa-botella-sintetica',
  'qa-lampara-sintetica',
]);

// Product cards may prepend image alt text (for example, “Placeholder”) to
// their accessible link name. Target the same-origin synthetic URL instead.
export function syntheticProductLinkSelector(slug) {
  if (!slugs.has(slug)) throw new Error('Unknown synthetic product slug');
  return `a[href*="/product/${slug}/"]`;
}
