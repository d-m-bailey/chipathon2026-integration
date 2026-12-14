# GF180 post-integration fill scripts

These scripts are adapted from Luighi Viton-Zorrilla's patched GF180
primitive-device fork at commit
`a263527893d34f0ea6b533508fbc878df54561ef`:

https://github.com/LuighiV/globalfoundries-pdk-libs-gf180mcu_fd_pr

Original path: `cells/klayout/scripts`. The Ruby was reformatted for local
maintenance. Local changes additionally honor the respective datatype-5 block layer
when selecting Metal1 through Metal5 fill sites. The upstream repository is
licensed under Apache-2.0. The SSCS Chipathon integration instructions select
this revision because it supports `no_scribe_line=true` for a padring-bounded
chip.

`fill_all.rb` is run automatically after full-chip GDS assembly. It adds dummy
COMP, Poly2, and Metal1 through Metal5 fill into dedicated hierarchical cells.


Blockers are read recursively, including transformed cells under `_lvs`.
Metal1–Metal5 use 34/5, 36/5, 42/5, 46/5 and 81/5 respectively. Each block
region is subtracted without additional spacing and affects only its own metal
level; generated dummy geometry may not intersect it.
