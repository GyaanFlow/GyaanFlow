# Design rules and why

These rules are checked by the tests where they can be. The research is about web pages and hiring in general, not
about this profile, so treat it as guidance rather than proof.

| Rule | Reason |
|---|---|
| Little visual complexity: one accent colour, no decorative noise, repeated card shapes | High visual complexity lowered first-impression appeal the most among 450 sites rated after 500 ms ([Reinecke et al., CHI 2013](https://iis.seas.harvard.edu/papers/reinecke13aesthetics.pdf)); simple and familiar layouts rated best within 50 ms ([Tuch et al., 2012](https://research.google/pubs/pub38315/)) |
| A familiar order: who, work, tools, activity, contact | Familiar ("prototypical") layouts are rated more appealing (Tuch et al.) |
| Key facts first; headings that say what follows; bold key phrases | Readers scan; clear headings and early key points help ([Nielsen Norman Group](https://www.nngroup.com/articles/f-shaped-pattern-reading-web-content/)) |
| Evidence before popularity: own projects, demos, tests, roles; stars only on cards | In interviews, employers read project ownership and activity as reliable signals and watcher or fork counts as unreliable ([Marlow & Dabbish, CSCW 2013](https://www.cs.cmu.edu/~xia/resources/Documents/Marlow-cscw13.pdf)) |
| No decorative badge row | Most developers surveyed did not see GitHub's achievement badges as showing coding skill ([Calefato et al.](https://arxiv.org/html/2303.14702v2)) |
| Motion plays once and ends within five seconds; none when reduced motion is requested | A picture has no pause button ([WCAG 2.2, 2.2.2](https://www.w3.org/WAI/WCAG22/Understanding/pause-stop-hide)) |
| Text contrast at least 4.5:1 in both themes | [WCAG 2.2, 1.4.3](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum) |
| Banner, cards, skills and activity have a phone layout; text is at least 10.5 px on screen | A picture scales down as a whole; GitHub's phone column measured 309 px |
| Every picture has a text alternative; links are also in a table | Pictures cannot be read or searched |
| Only claims that can be checked | Each project's `proof` line should be something a visitor can open and confirm |

## When you add something

- A new project: give it a `proof` that is true today (a demo, tests, your role). Remove it when it stops being true.
- A new colour: it must pass the contrast test.
- Resist adding widgets: each one competes with your projects for attention.
