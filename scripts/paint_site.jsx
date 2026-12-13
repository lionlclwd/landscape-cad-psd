#target photoshop
(function (job) {
    var s=stringIDToTypeID, c=charIDToTypeID, previous=app.documents.length?app.activeDocument:null;
    var originalTool=app.currentTool, originalColor=app.foregroundColor, dialogs=app.displayDialogs;
    var doc=null, targets={}, saved={}, used=[], step='open';
    function options() {
        var ref=new ActionReference();
        ref.putProperty(c('Prpr'),s('currentToolOptions'));
        ref.putEnumerated(c('capp'),c('Ordn'),c('Trgt'));
        return executeActionGet(ref).getObjectValue(s('currentToolOptions'));
    }
    function configure(tool, opts) {
        var cmd=new ActionDescriptor(), ref=new ActionReference();
        ref.putClass(s(tool)); cmd.putReference(c('null'),ref);
        cmd.putObject(c('T   '),s('null'),opts); executeAction(c('setd'),cmd,DialogModes.NO);
    }
    function preset(names) {
        for (var i=0;i<names.length;i++) {
            var ref=new ActionReference(), cmd=new ActionDescriptor();
            ref.putName(c('Brsh'),names[i]); cmd.putReference(c('null'),ref);
            try { executeAction(c('slct'),cmd,DialogModes.NO); return names[i]; } catch(err) {}
        }
        throw Error('Load brush preset '+names.join(' / '));
    }
    function diameter(size, soft) {
        var ref=new ActionReference(), cmd=new ActionDescriptor(), tip=new ActionDescriptor();
        ref.putEnumerated(c('Brsh'),c('Ordn'),c('Trgt')); cmd.putReference(c('null'),ref);
        tip.putUnitDouble(c('Dmtr'),c('#Pxl'),size);
        if (soft) tip.putUnitDouble(c('Hrdn'),c('#Prc'),0);
        cmd.putObject(c('T   '),c('Brsh'),tip); executeAction(c('setd'),cmd,DialogModes.NO);
    }
    function gray(value) {
        var color=new SolidColor(); color.rgb.red=value; color.rgb.green=value; color.rgb.blue=value; return color;
    }
    try {
        app.displayDialogs=DialogModes.NO;
        if (new File(job.output).exists) throw Error('Brush output already exists');
        doc=app.open(new File(job.stage));
        var tools=['paintbrushTool','dodgeTool','burnInTool'];
        for (var j=0;j<tools.length;j++) { app.currentTool=tools[j]; saved[tools[j]]=options(); }
        for (var i=0;i<job.passes.length;i++) {
            var pass=job.passes[i], tool=pass.tool, layer=targets[pass.layer];
            step=pass.path;
            if (!layer) {
                layer=pass.copy?targets[pass.copy].duplicate():doc.artLayers.add();
                targets[pass.layer]=layer; layer.name=pass.layer; doc.activeLayer=layer;
                if (!pass.copy && pass.base !== undefined) {
                    doc.selection.selectAll(); doc.selection.fill(gray(pass.base)); doc.selection.deselect();
                }
            }
            doc.activeLayer=layer;
            // Select the brush tip first. A full brush preset can also select the paintbrush tool.
            app.currentTool='paintbrushTool';
            var chosen=preset(pass.brush);
            if (app.currentTool!==tool) app.currentTool=tool;
            var settings=new ActionDescriptor(), stroke=ToolType.BRUSH, selectedSize=pass.diameter;
            var tipClass=options().getObjectType(s('brush'));
            if (tool==='paintbrushTool') {
                // Keep sampled tips, texture and scattering intact. A generic size descriptor
                // silently replaces a sampled tip with a computed circle in Photoshop 25.
                if (tipClass===s('sampledBrush')) {
                    selectedSize=options().getObjectValue(s('brush')).getUnitDoubleValue(s('diameter'));
                } else {
                    diameter(pass.diameter,pass.soft);
                }
                var marks=doc.artLayers.add(); marks.move(layer,ElementPlacement.PLACEBEFORE);
                doc.activeLayer=marks;
                app.foregroundColor=gray(pass.gray);
            } else {
                settings.putEnumerated(s('mode'),s('blendMode'),s(pass.range));
                settings.putInteger(s('exposure'),pass.exposure);
                stroke=tool==='dodgeTool'?ToolType.DODGE:ToolType.BURN;
                configure(tool,settings); diameter(pass.diameter,true);
            }
            var live=options();
            if (tool==='paintbrushTool' && live.getObjectType(s('brush'))!==tipClass) throw Error('Brush tip changed');
            if (tool!=='paintbrushTool' && (live.getInteger(s('exposure'))!==pass.exposure ||
                live.getEnumerationValue(s('mode'))!==s(pass.range))) throw Error('Tonal tool option mismatch');
            doc.pathItems.getByName(pass.path).strokePath(stroke,false);
            if (tool==='paintbrushTool') {
                marks.opacity=pass.opacity;
                layer=marks.merge(); layer.name=pass.layer; targets[pass.layer]=layer;
            }
            used.push(pass.path+' '+chosen+' '+tool+' '+selectedSize+'px '+(pass.exposure || pass.opacity)+'% '+typeIDToStringID(live.getObjectType(s('brush'))));
        }
        step='save original strokes';
        var psdOptions=new PhotoshopSaveOptions(); psdOptions.layers=true; psdOptions.embedColorProfile=true;
        doc.saveAs(new File(job.output),psdOptions,true,Extension.LOWERCASE);
        return used.join('\n');
    } catch(e) { throw Error(step+' / '+e.message+' line '+e.line); }
    finally {
        try {
            for (var key in saved) if (saved.hasOwnProperty(key)) { app.currentTool=key; configure(key,saved[key]); }
        } finally {
            app.foregroundColor=originalColor; app.currentTool=originalTool; app.displayDialogs=dialogs;
            if (doc) doc.close(SaveOptions.DONOTSAVECHANGES);
            if (previous) app.activeDocument=previous;
        }
    }
}(LANDSCAPE_JOB));
