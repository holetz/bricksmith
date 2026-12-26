// Addresses made from names the platform gave. A name can hold half a character (a lone surrogate), which
// `encodeURIComponent` throws on, stopping the screen that was being drawn: it becomes U+FFFD. The portal uses it too.
export const whole = (name) => {
  const text = String(name);
  return text.toWellFormed ? text.toWellFormed() : text.replace(/\p{Surrogate}/gu, "\uFFFD");
};
export const encoded = (name) => encodeURIComponent(whole(name));
