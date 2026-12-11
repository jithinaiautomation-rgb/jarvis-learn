# Worked example: fractions

The same lesson as three canvas calls. Copy the pattern, not the content.

1. `canvas_frame(kicker="Fractions", title="Equal parts of a whole", step=1, steps=3, question="If you cut a pizza into four equal slices and eat three, how would you write it?")`
   then `canvas_html(<contents of fractions-1.html>)`: a pizza, click a slice to eat it, the fraction updates. (Predict first, then play.)
2. They answer. `canvas_frame(step=2, question="Eat two of four slices, then cut it into eight. How many slices is the same amount?")`,
   `canvas_patch('#hint', text='Try the slider')`, and `canvas_html(<fractions-2.html>, append=True)` adds the "same amount" check.
3. They discover 2/4 = 4/8. `canvas_frame(step=3, question="Say in your own words why 2/4 and 4/8 are equal.")`, and
   `canvas_draw` circles the shaded halves and draws an equals sign between the two fractions while you confirm it.

Each file here runs on its own in the page, so you can paste one into `canvas_html` unchanged.
