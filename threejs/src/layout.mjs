export function safeAnchor(x, y, width, height) {
  return [
    Math.max(width * .085, Math.min(width * .915, x)),
    Math.max(height * .32, Math.min(height * .64, y)),
  ];
}
