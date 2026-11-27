tile_size = 400
fc_origin = RBA::DPoint::new(-0.3, -0.3)
fc_box = RBA::DBox::new(-2.8, -2.8, 2.8, 2.8)
fill_shape = RBA::DBox::new(-2.8, -2.8, 2.8, 2.8)
fill_cell = $ly.create_cell("Poly2_fill_cell")
fill_cell.shapes(Poly2_Dummy).insert($micron2dbu * fill_shape)
fc_box_in_dbu = $micron2dbu * fc_box
fc_origin_in_dbu = $micron2dbu * fc_origin
line_space = 2.4
row_step = $micron2dbu * RBA::DVector::new(5.6 + line_space, 1.6)
column_step = $micron2dbu * RBA::DVector::new(1.6, 5.6 + line_space)

tp = RBA::TilingProcessor::new
tp.frame = $chip
tp.dbu = $ly.dbu
tp.threads = $threads
tp.tile_size(tile_size, tile_size)
tp.tile_border(30, 30)
{"COMP" => COMP, "Poly2" => Poly2, "Poly2_Dummy" => Poly2_Dummy,
 "NDMY" => NDMY, "PMNDMY" => PMNDMY, "MTPMK" => MTPMK,
 "Nwell" => Nwell, "DNWELL" => DNWELL, "LVPWELL" => LVPWELL,
 "Dualgate" => Dualgate, "RES_MK" => RES_MK, "Pad" => Pad,
 "IND_MK" => IND_MK, "Metal1" => Metal1, "Metal2" => Metal2}.each do |name, layer|
  tp.input(name, $ly, $top_cell.cell_index, layer)
end
tp.var("space_to_Poly2_Dummy", line_space / $ly.dbu)
tp.var("space_to_COMP", 3.2 / $ly.dbu)
tp.var("space_to_Poly2", 5 / $ly.dbu)
tp.var("space_to_Nwell", 1 / $ly.dbu)
tp.var("space_to_DNWELL", 2 / $ly.dbu)
tp.var("space_to_LVPWELL", 1 / $ly.dbu)
tp.var("space_to_Dualgate", 1 / $ly.dbu)
no_scribe_line = defined?($no_scribe_line) && $no_scribe_line == "true"
tp.var("space_to_scribe_line", (no_scribe_line ? 0 : 26) / $ly.dbu)
tp.var("space_to_RES_MK", 19.7 / $ly.dbu)
tp.var("space_to_Pad", 6.7 / $ly.dbu)
tp.var("space_to_NDMY", 29.7 / $ly.dbu)
tp.var("space_to_Metal1", 2 / $ly.dbu)
tp.var("space_to_Metal2", 2 / $ly.dbu)
tp.var("space_to_IND_MK", 3.0 / $ly.dbu)
tp.var("space_to_MTPMK", 3.0 / $ly.dbu)
tp.var("space_to_PMNDMY", 8 / $ly.dbu)
tp.output("to_fill", TilingOperator::new($ly, $fill_cell_poly2,
  fill_cell.cell_index, fc_box_in_dbu, row_step, column_step, fc_origin_in_dbu))
tp.queue(%q{
var Nwell_ring = Nwell.sized(space_to_Nwell) - Nwell.sized(-space_to_Nwell);
var DNWELL_ring = DNWELL.sized(space_to_DNWELL) - DNWELL.sized(-space_to_DNWELL);
var LVPWELL_ring = LVPWELL.sized(space_to_LVPWELL) - LVPWELL.sized(-space_to_LVPWELL);
var Dualgate_ring = Dualgate.sized(space_to_Dualgate) - Dualgate.sized(-space_to_Dualgate);
var scribe_line_ring = _frame - _frame.sized(-space_to_scribe_line);
var fill_region = _tile & _frame
  - COMP.sized(space_to_COMP) - Poly2.sized(space_to_Poly2)
  - Poly2_Dummy.sized(space_to_Poly2_Dummy) - Nwell_ring - DNWELL_ring
  - LVPWELL_ring - Dualgate_ring - scribe_line_ring
  - RES_MK.sized(space_to_RES_MK) - Pad.sized(space_to_Pad)
  - Metal1.sized(space_to_Metal1) - Metal2.sized(space_to_Metal2)
  - IND_MK.sized(space_to_IND_MK) - MTPMK.sized(space_to_MTPMK)
  - NDMY.sized(space_to_NDMY) - PMNDMY.sized(space_to_PMNDMY);
_output(to_fill, fill_region)})
begin
  $ly.start_changes
  tp.execute("Tiled fill")
ensure
  $ly.end_changes
end

