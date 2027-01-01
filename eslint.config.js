/** ESLint only looks for unused code. The formatting is checked by Prettier. */
export default [
  { ignores: ["static/vendor/", "staticfiles/"] },
  {
    files: ["**/*.js", "**/*.mjs"],
    rules: {
      // `const { password, ...rest } = user` leaves out a field: `password` is not used on purpose
      "no-unused-vars": ["error", { ignoreRestSiblings: true }],
    },
  },
];
