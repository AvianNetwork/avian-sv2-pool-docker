# web/assets

Two kinds of file live here and the difference matters: one kind is meant to be
edited and the other must not be.

## This service's own files

| File | What it is |
| --- | --- |
| `app.css` | the page's styling |
| `app.js` | the page's behaviour |
| `theme.js` | applies a stored light/dark choice, before the page paints |
| `settings.js` | the Settings section, where `SETTINGS_FILE` turns it on |
| `pool-icon.png` | the Avian Solo Pool Umbrel app's icon, the tab icon under `HOME_POOL=1`; not an Avian brand file |
| `pool-banner.jpg` | the app's banner, 1600x533 JPEG q84: behind the intro on wide screens under `HOME_POOL=1` and at the top of the repository README; not an Avian brand file |

Edit these freely; they are this repository's code. They sit here rather than
inside `web/app.py` so the page's Content-Security-Policy can be
`style-src 'self'; script-src 'self'` instead of `'unsafe-inline'`, which is
the difference between a policy that forbids injected code and one that merely
says where code comes from. It also took `web/app.py` from 861 lines to 420,
most of the removed bulk being CSS and JS inside a Python string literal where
no editor, linter or formatter could reach it.

All three are served with a hash of their own contents in the url, so a
rebuild changes the url and no browser can be left running the previous
version of one against the current page.

`theme.js` is separate from `app.js`, and loaded from `<head>` rather than the
end of `<body>`, for one reason: it has to run before the first paint.
Somebody who chose the light theme on a machine set to dark would otherwise
watch the page load dark and flip, on every load. It is nine lines and sets
one attribute; `app.css` decides what that attribute means.

## Vendored

| File | What it is |
| --- | --- |
| `uplot.js` | uPlot 1.6.32, `dist/uPlot.iife.min.js`, 51 kB |
| `uplot.css` | uPlot 1.6.32, `dist/uPlot.min.css`, 1.9 kB |

From <https://unpkg.com/uplot@1.6.32/dist/>, which is the npm package the
project publishes, and unmodified. MIT, and the licence header is the first
line of each file. Upstream is <https://github.com/leeoniya/uPlot>.

Here rather than on a CDN because the page's Content-Security-Policy is
`script-src 'self'`: a CDN would mean naming an origin that is allowed to run
code on a page that shows mining payouts, and a deployment on a machine with
no route to the internet would silently lose its charts. Both files are in
the image and served by `web/app.py` from the same table as everything else,
with a hash of their contents in the url.

It draws the two charts under **History**. What it is there for is the parts
that were not worth hand-drawing twice: a crosshair that reads every series
at once, drag to zoom with a double click to come back, and a legend entry
that hides its line on a click. `web/assets/app.js` holds the wiring, and the
comment above `CHART_H` says what the data shape demands of it.

Two consequences worth knowing. A chart is a canvas, so it cannot follow a
theme the way the rest of the page does: colours are resolved at draw time
through a probe element, which is also what turns a `light-dark()` custom
property into an actual colour, and `applyTheme()` redraws. And a null is a
gap rather than a zero, so `alignSeries()` puts an empty x position in the
middle of any stretch the sampler did not cover.

To update it, replace both files from the same `dist/` path at the new
version, change the version here, and rebuild. Nothing else refers to it by
version.

## The theme

The page follows the system preference and offers a menu in the masthead to
override it: **System**, **Light**, **Dark**, each with its own icon and a
tick on the one in force. System is a state in its own right rather than the
absence of a choice, because somebody who picked Dark needs a way back to
following their machine.

The masthead shows the icon alone - a sun, a moon or a monitor - and the
words live in the menu, where all three are visible at once and the reader is
choosing between them. One word out of three, up in the header, is a label
for a state nobody asked about.

Because the button is a picture, its accessible name is a visually-hidden
span that `app.js` keeps in step with the icon, and the same text goes in the
`title` for everyone else. A stale label on an icon-only control is worse
than none: it is confidently wrong.

It is a menu rather than a button that cycles, so choosing a theme never means
passing through one you did not want. The ARIA is a menu button:
`aria-haspopup` and `aria-expanded` on the button, `role="menu"` on the panel,
and `role="menuitemradio"` on each row, because the three rows are one choice
and not three commands. Arrow keys, Home and End move within it, Escape
leaves it, and focus never stays inside a panel that has closed.

## Icons

Drawn once in an inline sprite at the top of `<body>` and pulled in by
`<use>`, so each shape costs no request of its own. They carry no colour:
`fill`, `stroke` and `stroke-width` are inherited properties, so `app.css`
sets them on `.icon` and they reach inside the `<use>` shadow tree from
there, which is why `currentColor` makes every icon follow its link and its
theme without knowing about either.

None of the sprite's icons is a logo. The two logos the page does show,
Discord's and GitHub's, are their owners' own files in the brand table above
rather than drawings of them: they are `<img>` and not `<use>`, because they
carry their own colour and may not be given the page's.

Each mark sits beside a word and never replaces one. Three of the five footer
links are GitHub repositories and carry the same logo, so an icon-only footer
would say less than the text it replaced.

Both themes are written in `app.css` as `light-dark()` pairs in one `:root`
block, not as a second palette behind a `@media (prefers-color-scheme: dark)`
query. That second palette is the thing this file kept getting wrong: it ended
up written three times, one copy silently won, and the page served a white
wordmark on white paper to anybody whose system asked for a light page. A
token whose two values sit on one line cannot drift from itself.

Forcing a theme is then a change of `color-scheme` and nothing else, which has
the side benefit of theming the native `<select>` and the search inputs too.
The one thing the pairs cannot carry is *which wordmark shows*, since that is
`display` and `light-dark()` is a colour function, so that single rule tests
the theme twice.

## Brand files

Official Avian Network files, copied **unmodified** from
<https://brand.avn.network/>. The guidelines are explicit that the supplied
files are used as-is: never recoloured, stretched, rotated, redrawn or
combined with other symbols. **Nothing in this section should be edited.** To
update, re-download from the source above.

Each Avian file below is at `brand.avn.network/assets/<name>`, which is
where to re-download it from.

| File | Served on |
| --- | --- |
| `wordmark-testnet-gradient.svg` | testnet, light theme |
| `logomark-testnet.svg` | testnet, as the favicon |
| `wordmark-gradient.svg` | mainnet, light theme |
| `logomark-gradient.svg` | mainnet, as the favicon |
| `wordmark-white.svg` | both, dark theme |
| `fonts/Inter-Variable.woff2` | both |
| `fonts/RobotoMono-Variable.woff2` | both |

Two other owners' marks are vendored on the same terms, for the footer links
that point at them. Both are used unmodified, and both owners supply a black
and a white version precisely because the mark may not be recoloured, so both
ship and the theme shows one.

| File | Source |
| --- | --- |
| `discord-symbol-black.svg` | `discord.com/branding`, Symbol pack |
| `discord-symbol-white.svg` | `discord.com/branding`, Symbol pack |
| `github-invertocat-black.svg` | `brand.github.com/foundations/logo`, `GitHub_Logos.zip` |
| `github-invertocat-white.svg` | `brand.github.com/foundations/logo`, `GitHub_Logos.zip` |

Both identities are vendored so that one image can serve either chain, but
`web/app.py` builds its asset table from the network it was started on, so the
other identity's marks are not merely unused: they have no url, and a running
deployment cannot be talked into serving the wrong network's logo.

## Which marks go with which network

The guidelines reserve the teal/mint identity for mainnet and give the
purple/blue Testnet palette to "tools, wallets, and environments running on
the Avian testnet". They also say never to mix the two identities in the same
context, because the colour difference is the thing that tells somebody which
network they are on. A pool that pays testnet coins must not wear mainnet
teal, and one paying real AVN must not wear testnet purple.

That is why the marks, the palette and the page's wording all come from a
single dict in `web/app.py` keyed on the network. The colour is not decoration
here; it is the claim about which coins this pays, and the two bird logomarks
differ by exactly that - the same artwork with teal gradient stops in one and
purple in the other.

The brand set has no white *testnet* wordmark, so the page uses the two marks
the guidelines do supply for the two surfaces it has: the testnet gradient
wordmark in the light theme, and the plain white wordmark in the dark theme,
which is what "use the white variant on dark backgrounds" asks for. The white
mark carries no colour and so asserts neither network, and the Testnet badge
beside it states which one this is in both themes.

Boxing the testnet mark on a white panel to avoid the swap was the other
option and is the wrong one: it invents a background the guidelines never ask
for, in order to dodge a variant they already provide.

## The pool's own marks

This is an unofficial pool, so it has an identity of its own alongside the
network's. Two files, and nothing else here belongs to it:

| File | What it is |
| --- | --- |
| `avian-sv2-banner.png` | the master: a social card, bird and lettering on a dark field, 1672x941. Not served |
| `avian-sv2-banner-og.jpg` | what is served: scaled to 1200x675, JPEG q92 4:4:4, 178 kB |

The operator supplied three other masters, a square logo and the lettering
on its own as PNG and as SVG. They were used for a tab icon and a masthead
lockup, both of which were reverted in favour of Avian's own marks, so they
are gone from this directory rather than sitting in it unreferenced. The
operator holds the originals; they are not recoverable from here.

The page itself wears Avian's marks and not these. That is a deliberate split
and worth keeping: a reader already on the page can see what this is from the
heading and the footer, so the masthead is better spent saying which network
pays them, while a link posted in a chat window arrives with no page around it
and has to introduce a pool nobody there has heard of. So the tab icon stays
the network's logomark, which is also what makes a row of tabs legible when
mainnet and testnet are both open, and the preview card is the pool's own.

The preview is JPEG and not PNG because the banner is a photographic field
with no transparency, where PNG costs 832 kB against 178. Chroma subsampling
is off: the card is mostly lettering, and 4:2:0 is where crisp text edges go
to die. 1200x675 is the ratio the master already has, so nothing is cropped,
and it is under the 300 kB that some chat clients refuse to fetch past.

It is mainnet only. The artwork is cyan and silver, which is mainnet's palette
by the rule in the section above, so a testnet deployment gets a preview card
with no image rather than one in the wrong network's colours.
`head_marks()` in `web/app.py` is where that is decided.

To regenerate it after changing the master, the recipe is Pillow's
`resize(..., Image.LANCZOS)` and
`save(..., optimize=True, quality=92, progressive=True, subsampling=0)`.

## Fonts

Inter and Roboto Mono are both under the SIL Open Font License 1.1, whose
terms are in `fonts/Inter-OFL.txt` and `fonts/RobotoMono-OFL.txt`. The licence
requires those to travel with the font files, which is why they are here
rather than referenced.

They are vendored rather than loaded from a CDN because the page must render
with no outbound network: the service's whole point is that a deployment needs
nothing reachable to serve one page, and its `Content-Security-Policy` allows
no third-party origin.
