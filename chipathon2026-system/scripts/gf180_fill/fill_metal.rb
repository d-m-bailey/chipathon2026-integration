tile_size = 500.0
fc_box = RBA::DBox::new(-1.0, -1.0, 1.0, 1.0)
fill_shape = RBA::DBox::new(-1.0, -1.0, 1.0, 1.0)
do_layers = ["Metal1", "Metal2", "Metal3", "Metal4", "Metal5"]
metal_layers = {"Metal1" => Metal1, "Metal2" => Metal2, "Metal3" => Metal3,
  "Metal4" => Metal4, "Metal5" => Metal5}
block_layers = {"Metal1" => Metal1_Blk, "Metal2" => Metal2_Blk,
  "Metal3" => Metal3_Blk, "Metal4" => Metal4_Blk, "Metal5" => Metal5_Blk}
fill_layers = {"Metal1" => Metal1_Dummy, "Metal2" => Metal2_Dummy,
  "Metal3" => Metal3_Dummy, "Metal4" => Metal4_Dummy, "Metal5" => Metal5_Dummy}
fill_cells = {"Metal1" => $fill_cell_metal1, "Metal2" => $fill_cell_metal2,
  "Metal3" => $fill_cell_metal3, "Metal4" => $fill_cell_metal4,
  "Metal5" => $fill_cell_metal5}
line_spaces = {"Metal1" => 1.2, "Metal2" => 1.2, "Metal3" => 1.2,
  "Metal4" => 1.2, "Metal5" => 2}
previous_metals = {"Metal1" => Poly2, "Metal2" => Metal1, "Metal3" => Metal2,
  "Metal4" => Metal3, "Metal5" => Metal4}
empty_layer = $ly.insert_layer(RBA::LayerInfo::new())
subsequent_metals = {"Metal1" => Metal2, "Metal2" => Metal3,
  "Metal3" => Metal4, "Metal4" => Metal5, "Metal5" => empty_layer}
metals_ignore_active = {"Metal1" => $Metal1_ignore_active,
  "Metal2" => $Metal2_ignore_active, "Metal3" => $Metal3_ignore_active,
  "Metal4" => $Metal4_ignore_active, "Metal5" => $Metal5_ignore_active}
fc_origins = {"Metal1" => RBA::DPoint::new(0.0, 0.0),
  "Metal2" => RBA::DPoint::new(0.5, 0.5),
  "Metal3" => RBA::DPoint::new(1.0, 1.0),
  "Metal4" => RBA::DPoint::new(1.5, 1.5),
  "Metal5" => RBA::DPoint::new(2.0, 2.0)}

do_layers.each do |metal|
  fill_cell = $ly.create_cell("#{metal}_fill_cell")
  fill_cell.shapes(fill_layers[metal]).insert($micron2dbu * fill_shape)
  row_step = $micron2dbu * RBA::DVector::new(2 + line_spaces[metal], 0.5)
  column_step = $micron2dbu * RBA::DVector::new(0.5, 2 + line_spaces[metal])
  tp = RBA::TilingProcessor::new
  tp.frame = $chip
  tp.dbu = $ly.dbu
  tp.threads = $threads
  tp.tile_size(tile_size, tile_size)
  tp.tile_border(30, 30)
  {"Metal" => metal_layers[metal], "Metal_Dummy" => fill_layers[metal],
   "Metal_Blk" => block_layers[metal],
   "subsequent_metal" => subsequent_metals[metal],
   "previous_metal" => previous_metals[metal], "FuseTop" => FuseTop,
   "POLYFUSE" => POLYFUSE, "FUSEWINDOW_D" => FUSEWINDOW_D,
   "PMNDMY" => PMNDMY, "MTPMK" => MTPMK, "OTP_MK" => OTP_MK,
   "Poly2" => Poly2, "Metal1" => Metal1, "Metal2" => Metal2,
   "Metal3" => Metal3, "Metal4" => Metal4, "Metal5" => Metal5}.each do |name, layer|
    tp.input(name, $ly, $top_cell.cell_index, layer)
  end
  tp.var("space_to_Metal_Dummy", line_spaces[metal] / $ly.dbu)
  tp.var("space_to_Metal", 2.0 / $ly.dbu)
  tp.var("space_to_subsequent_Metal", 2.0 / $ly.dbu)
  tp.var("space_to_previous_Metal", 2.0 / $ly.dbu)
  ["FuseTop", "POLYFUSE", "FUSEWINDOW_D", "PMNDMY", "MTPMK", "OTP_MK"].each do |name|
    tp.var("space_to_#{name}", 6.0 / $ly.dbu)
  end
  no_scribe_line = defined?($no_scribe_line) && $no_scribe_line == "true"
  tp.var("space_to_scribe_line", (no_scribe_line ? 0 : 26) / $ly.dbu)
  tp.output("to_fill", TilingOperator::new($ly, fill_cells[metal],
    fill_cell.cell_index, $micron2dbu * fc_box, row_step, column_step,
    $micron2dbu * fc_origins[metal]))
  adjacent_exclusions = metals_ignore_active[metal] ? "" : %q{
                  - previous_metal.sized(space_to_previous_Metal)
                  - subsequent_metal.sized(space_to_subsequent_Metal)}
  tp.queue(%Q{
var scribe_line_ring = _frame - _frame.sized(-space_to_scribe_line);
var fill_region = _tile & _frame
  - Metal.sized(space_to_Metal) - Metal_Dummy.sized(space_to_Metal_Dummy)
  - Metal_Blk
  #{adjacent_exclusions}
  - FuseTop.sized(space_to_FuseTop) - POLYFUSE.sized(space_to_POLYFUSE)
  - FUSEWINDOW_D.sized(space_to_FUSEWINDOW_D) - PMNDMY.sized(space_to_PMNDMY)
  - MTPMK.sized(space_to_MTPMK) - OTP_MK.sized(space_to_OTP_MK)
  - scribe_line_ring;
_output(to_fill, fill_region)})
  begin
    $ly.start_changes
    tp.execute("Tiled fill")
  ensure
    $ly.end_changes
  end
end

