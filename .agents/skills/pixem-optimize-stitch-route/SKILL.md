---
name: pixem-optimize-stitch-route
description: Optimizes embroidery stitch routes, partition stitch order, and digitization parameters in Pixem using the MCP server and verifies jump/trim reductions.
---

# Optimizing Embroidery Stitching in Pixem

This skill guides you through optimizing stitch routes, partition stitch order, and digitization efficiency in the active Pixem project via the Pixem MCP server. All state mutations push onto Pixem's undo stack and can be reverted with `pixem_undo`.

## Workflow

### Step 1: Measure Baseline & Inspect the Project
1. Call `pixem_get_project_info` to list the layers, visibility, and hoop configuration.
2. Call `pixem_get_stitch_plan_summary` to capture the baseline metrics:
   * `total_stitches`, `total_trims`, `total_jumps`
   * `color_changes`, `color_stops`, `blocks`
   * `total_thread_length_mm`, `estimated_duration_sec`
   * `exceeds_hoop`, `warnings`
3. Optionally call `pixem_render_stitch_preview(view_mode="technical", show_hoop=True)` to visually inspect current jump/trim lines and stitch coverage.
4. For each visible layer, call `pixem_get_layer_details(layer_uuid)` to inspect its ordered `partitions` list (`uuid`, `name`, `color`) and current `embroidery_params`.

### Step 2: Optimize Partition Stitch Order (Before Routing)
Partition order directly controls both thread changes and travel-path hiding:
* **Buried travel bridges (`covered_colors`)**: Pixem's route optimizer allows an earlier partition in a layer to hide connecting travel stitches underneath pixels belonging to **later-stitched** partitions in the same layer, keeping bridges invisible on the finished embroidery.
* **Color-change coalescing**: Adjacent partitions with the same color coalesce into a single thread block. Splitting a color across non-adjacent positions increases `color_changes` and `color_stops` (watch for `warnings` about PES color-stop limits).

1. Review each visible layer's `partitions` order from `pixem_get_layer_details`.
2. When visually safe (respecting intentional layering/overlap):
   * Group fragmented or background/base colors earlier so later dense fills can cover their travel bridges.
   * Keep fine foreground details and outlines near the end so they stitch cleanly on top.
   * Group adjacent same-color partitions when doing so does not break visual overlap.
3. Apply any reordering with `pixem_update_layer_partitions(layer_uuid, partition_uuids)`.

### Step 3: Run Deterministic Route Optimization per Partition
For each target partition in a visible layer:
1. Call Pixem's built-in 3-stage optimizer via MCP:
   ```json
   pixem_optimize_partition_route(
     layer_uuid="...",
     partition_uuid="...",
     use_covered_colors=true,
     allow_foreign_bridges=false
   )
   ```
   * **Do NOT** decode `pixem_get_layer_image` to manually build pixel-by-pixel `rect` routes for standard optimization. Pixem's internal `PathFinder.optimize_route` engine already performs Open-TSP island ordering, orthogonal-first Warnsdorff traversal, Open 2-Opt / Or-Opt refinement, intra-component corner-BFS dead-end escapes, and stitch-order-aware bridge routing deterministically.
2. **Bridge policy trade-offs**:
   * Keep `use_covered_colors=true` and `allow_foreign_bridges=false` as the safe default so bridges never cross already-stitched contrasting colors.
   * Only enable `allow_foreign_bridges=true` selectively on a partition if trims/jumps remain excessive and surrounding already-stitched colors are visually close enough that a running bridge will blend in. Always verify visually afterward (Step 5).

#### Surgical Manual Overrides (Rare Edge Cases)
Only drop down to `pixem_get_partition_route`, `pixem_find_auto_path`, and `pixem_set_partition_route` when a specific partition needs a custom hand-tuned sequence that the automatic optimizer should not override:
* **Use `pixem_get_partition_route(layer_uuid, partition_uuid)` as the pixel source of truth.** Never gather "all pixels of that color" from the layer image—a single color may be split across multiple partitions, and pulling from the PNG would duplicate stitches.
* **Intra-component `path` shapes are valid.** Not every connected component has a pure pixel-adjacent Hamiltonian path (e.g., branching shapes like `T` or `+`); short connecting `path` shapes inside a component eliminate dead-end jump stitches.
* To find a weighted bridge between two pixel coordinates, use `pixem_find_auto_path(layer_uuid, partition_uuid, start_x, start_y, end_x, end_y, use_weights=true, simplify=true)` and apply the updated shape list with `pixem_set_partition_route(layer_uuid, partition_uuid, route_json)`.

### Step 4: Review Digitization Parameters & Warnings (When Warranted)
Check `warnings` from `pixem_get_stitch_plan_summary` and `embroidery_params` from `pixem_get_layer_details`:
* **`min_jump_stitch_length_mm`**: Controls the Band 2 / Band 3 trim threshold. Adjusting it via `pixem_set_layer_embroidery_params` can reduce unnecessary trims or long untrimmed jumps according to the user's machine/thread preference.
* **`fill_method`, `fill_underlay`, `row_spacing_mm`, `max_stitch_length_mm`, `pull_compensation_mm`**: Only modify these if `warnings` indicate an issue (e.g., excessive stitch density or hoop overflow) or the user explicitly asks to tune stitch style/density, as they change the visual appearance of the fill.
* **`exceeds_hoop`**: Report if `exceeds_hoop` is `true`; only call `pixem_fit_layer_to_hoop` if the user asks or confirms resizing.

### Step 5: Verify Improvements & Report
1. Call `pixem_get_stitch_plan_summary` again and compare against the Step 1 baseline.
2. If any change increased `total_jumps`, `total_trims`, or `color_changes` undesirably—or introduced unwanted visual artifacts—revert with `pixem_undo`.
3. Optionally call `pixem_render_stitch_preview(view_mode="technical", show_hoop=True)` (or `"realistic"`) to confirm clean travel paths and stitch coverage.
4. Summarize the before/after metrics (`total_stitches`, `total_jumps`, `total_trims`, `color_stops`, `estimated_duration_sec`, `warnings`) and any parameter or order changes applied.
