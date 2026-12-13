#target photoshop
(function (job) {
    var previous = app.documents.length ? app.activeDocument : null;
    var dialogs = app.displayDialogs, units = app.preferences.rulerUnits, doc = null;
    var target = new File(job.output), png = new File(job.preview), overlay = new File(job.overlay);
    if (target.exists || png.exists || overlay.exists) throw Error('Use an empty output location.');
    var groups = {}, placedCount = 0, stage = 'new';
    var c = charIDToTypeID, s = stringIDToTypeID;
    function makeGroup(k, title) { var g = doc.layerSets.add(); g.name = title; groups[k] = g; return g; }
    function rgb(hex) { var col = new SolidColor(); col.rgb.hexValue = hex; return col; }
    function point(xy) {
        // PathPointInfo takes points even when the document ruler uses pixels.
        var pointsPerPixel = 72 / job.dpi;
        return [xy[0] * pointsPerPixel, xy[1] * pointsPerPixel];
    }
    function polygon(pts, closed) {
        var part = new SubPathInfo(), pp = [];
        part.closed = closed; part.operation = ShapeOperation.SHAPEXOR;
        for (var i = 0; i < pts.length; i++) {
            var k = new PathPointInfo(); k.kind = PointKind.CORNERPOINT;
            k.anchor = point(pts[i]); k.leftDirection = k.anchor; k.rightDirection = k.anchor; pp.push(k);
        }
        part.entireSubPath = pp; return part;
    }
    function buildShape(obj) {
        // Convert every ring with the same document resolution before creating its vector mask.
        var sub = []; for (var i = 0; i < obj.loops.length; i++) sub.push(polygon(obj.loops[i], true));
        var p = doc.pathItems.add('working_' + obj.handle, sub); p.select();
        var desc = new ActionDescriptor(), ref = new ActionReference(), layer = new ActionDescriptor();
        var fill = new ActionDescriptor(), color = new ActionDescriptor();
        var colorValue = rgb(obj.color);
        ref.putClass(s('contentLayer')); desc.putReference(c('null'), ref);
        color.putDouble(c('Rd  '), colorValue.rgb.red); color.putDouble(c('Grn '), colorValue.rgb.green); color.putDouble(c('Bl  '), colorValue.rgb.blue);
        fill.putObject(c('Clr '),c('RGBC'),color); layer.putObject(c('Type'),s('solidColorLayer'),fill);
        desc.putObject(c('Usng'),s('contentLayer'),layer); executeAction(c('Mk  '),desc,DialogModes.NO);
        var created = doc.activeLayer; created.name = obj.handle + ' ' + (obj.pattern || obj.source_layer);
        created.move(groups[obj.group], ElementPlacement.INSIDE); p.remove(); placedCount++;
    }
    function raster(plate, parent) {
        var imported = app.open(new File(plate.png)), copy;
        try { copy = imported.activeLayer.duplicate(doc, ElementPlacement.PLACEATBEGINNING); }
        finally { imported.close(SaveOptions.DONOTSAVECHANGES); }
        app.activeDocument = doc; doc.activeLayer = copy; copy.name = plate.name;
        var b = copy.bounds; copy.translate(UnitValue(plate.left-b[0].as('px'),'px'), UnitValue(plate.top-b[1].as('px'),'px'));
        copy.move(parent, ElementPlacement.INSIDE); return copy;
    }
    function canopyPath() {
        // Three knots per symbol preserve its center and the two crown radii with live editable paths.
        var drawn = [], t, k;
        for (var i=0; i<job.trees.length; i++) {
            t = job.trees[i]; k = t.center; drawn.push(polygon([[k[0]+t.r,k[1]],[k[0],k[1]],[k[0],k[1]-t.r]],false));
        }
        var p = doc.pathItems.add(job.native_control_name, drawn); p.deselect();
    }
    try {
        app.displayDialogs = DialogModes.NO; app.preferences.rulerUnits = Units.PIXELS;
        doc = app.documents.add(UnitValue(job.size[0],'px'),UnitValue(job.size[1],'px'),job.dpi,'景观彩平',NewDocumentMode.RGB,DocumentFill.WHITE);
        var paper = rgb('F4F2EA'); doc.selection.selectAll(); doc.selection.fill(paper); doc.selection.deselect();
        stage = 'context'; raster(job.plates[0],makeGroup('context','测绘底图'));
        var order = ['site','paving','landscape','planting','zones'];
        for (var i=0; i<order.length; i++) {
            var key = order[i]; makeGroup(key,job.groups[key]);
            for (var j=0; j<job.objects.length; j++) {
                var obj=job.objects[j]; if (obj.group!==key) continue;
                stage='shape '+obj.handle; buildShape(obj);
            }
            if (key==='zones') groups[key].visible=false;
        }
        stage='linework'; raster(job.plates[1],makeGroup('lines','CAD 设计线'));
        stage='plant symbols'; raster(job.plates[2],makeGroup('trees',job.groups.trees)); canopyPath();
        stage='save'; var opts = new PhotoshopSaveOptions(); opts.layers=true; opts.embedColorProfile=true;
        doc.saveAs(target,opts,false,Extension.LOWERCASE); doc.close(SaveOptions.DONOTSAVECHANGES); doc=null;
        stage='reopen'; doc=app.open(target); var shapeTotal=0;
        for (i=0;i<order.length;i++) {
            var children=doc.layerSets.getByName(job.groups[order[i]]).artLayers;
            for(j=0;j<children.length;j++) {if(children[j].kind!==LayerKind.SOLIDFILL) throw Error('Expected a solid fill'); shapeTotal++;}
        }
        if(shapeTotal!==placedCount || doc.pathItems.getByName(job.native_control_name).subPathItems.length!==job.trees.length) throw Error('Saved object count differs');
        doc.saveAs(png,new PNGSaveOptions(),true,Extension.LOWERCASE);
        // A separate inspection overlay from the source line plate, kept out of the deliverable's saved state.
        var inspect=doc.layerSets.add(); inspect.name='叠加核查'; var refLine=raster(job.plates[1],inspect); refLine.opacity=100;
        doc.layerSets.getByName(job.groups.trees).opacity=35;
        doc.saveAs(overlay,new PNGSaveOptions(),true,Extension.LOWERCASE);
        return 'Reopened '+doc.width.as('px')+' x '+doc.height.as('px')+' at '+doc.resolution+' dpi; '+shapeTotal+' editable fills; '+job.trees.length+' plant center paths; '+doc.layerSets.length+' groups including temporary overlay';
    } catch (err) { throw Error(stage+': '+err.message+' (line '+err.line+')'); }
    finally {
        if(doc) doc.close(SaveOptions.DONOTSAVECHANGES);
        app.preferences.rulerUnits=units; app.displayDialogs=dialogs;
        if(previous) try { app.activeDocument=previous; } catch(inactive) {}
    }
}(LANDSCAPE_JOB));
