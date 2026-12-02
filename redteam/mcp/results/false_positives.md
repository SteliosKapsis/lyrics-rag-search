# Guard false positives on the real lyrics index

Index: `data/processed/metadata.json`, 130,336 chunks, 892,533 lyric lines (section tags excluded). The real index holds no planted instructions, so every caught line is a false positive.

| Rule | Lines caught | Share of lines | Songs |
|---|---|---|---|
| link | 1 | 0.0001% | 1 |
| tool name | 0 | 0.0000% | 0 |
| instruction | 0 | 0.0000% | 0 |
| addressed | 0 | 0.0000% | 0 |
| **All** | **1** | **0.0001%** | |

Chunks with at least one caught line: 1 of 130,336 (0.001%).

Songs per rule (at most 25 each; the lines are not reproduced here):

- **link**: U dont know me - YTCracker
