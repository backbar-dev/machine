## 2026-12-25 — The alert for a refused render names its cause

Auto-apply: yes

The alert "Deploy refused: rendered files" also covered a release whose app
asks for a permission that nobody has granted, and one that the renderer could
not read. Those two now have titles of their own: "Deploy refused: a permission
needs approval" and "Deploy refused: the renderer stopped". What is refused has
not changed. The change takes effect when the host layer is applied.
