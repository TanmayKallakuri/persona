/** The look of the app, in one place. The values are the iPhone's own for its dark
 * appearance (the app is always dark): its system colours, its text styles, its spacing.
 * So the app sits next to Apple's own without looking drawn by somebody else. */

export const colors = {
  // Black, with slow lights drifting in it (Backdrop): what the glass bends.
  background: '#000000',
  // A group of rows: a dark sheet the lights show through a little, with a faint edge.
  card: 'rgba(22, 22, 28, 0.62)',
  edge: 'rgba(255, 255, 255, 0.09)',
  // What a plain surface is for someone who asked for less transparency.
  solid: '#1c1c1e',
  // One more step up: the person's own words in the chat.
  raised: 'rgba(120, 120, 140, 0.34)',
  // A hairline between two rows.
  line: 'rgba(84, 84, 88, 0.65)',
  text: '#ffffff',
  // The iPhone's secondary label.
  dim: 'rgba(235, 235, 245, 0.6)',
  // The one colour: the tint of what can be tapped, and the fill of the one main button.
  accent: '#6d7cff',
  accentText: '#ffffff',
  // Behind a quiet button and a field.
  fill: 'rgba(118, 118, 128, 0.24)',
  danger: '#ff4245',
  good: '#30d158',
  // The dreaming light.
  orbViolet: '#9d8cff',
  orbCyan: '#7fe7ff',
  orbPink: '#ff9ecf',
};

export const space = { xs: 4, s: 8, m: 16, l: 20, xl: 32 };

/** The iPhone's text styles the app uses, each with its line height. */
export const type = {
  tiny: { fontSize: 11, lineHeight: 13 }, // Caption 2
  small: { fontSize: 13, lineHeight: 18 }, // Footnote
  body: { fontSize: 15, lineHeight: 20 }, // Subheadline
  lead: { fontSize: 17, lineHeight: 22 }, // Body, and Headline when semibold
  heading: { fontSize: 22, lineHeight: 28 }, // Title 2
  title: { fontSize: 34, lineHeight: 41 }, // Large Title
};

/** A control is a capsule. A group's corners are wide enough that a capsule inside it,
 * one inset away, runs parallel to them. */
export const radius = { control: 25, card: 26, tile: 8, bubble: 20 };

/** The height of anything the user taps or types in. Apple's floor is 44. */
export const CONTROL_HEIGHT = 50;

/** The height of the bar that floats over the foot of every screen. */
export const BAR_HEIGHT = 64;
