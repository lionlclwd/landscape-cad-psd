#target photoshop
(function (job) {
    var oldDialogs = app.displayDialogs, oldUnits = app.preferences.rulerUnits;
    var original = null, work = null, openedHere = false, previous = app.documents.length ? app.activeDocument : null;
    var target = new File(job.output), png = new File(job.preview);
    if (target.exists || png.exists) throw Error('Choose an unused PSD and preview path.');
    function findLayer(doc, name) {
        for (var i = 0; i < doc.layers.length; i++) if (doc.layers[i].name === name) return doc.layers[i];
        throw Error('Missing source layer: ' + name);
    }
    function clippedColor(parent, spec) {
        var base = findLayer(parent, spec.source);
        parent.activeLayer = base;
        var s = stringIDToTypeID, c = charIDToTypeID;
        var desc = new ActionDescriptor(), ref = new ActionReference(), layer = new ActionDescriptor();
        var fill = new ActionDescriptor(), color = new ActionDescriptor();
        ref.putClass(s('contentLayer')); desc.putReference(c('null'), ref);
        color.putDouble(c('Rd  '), spec.rgb[0]); color.putDouble(c('Grn '), spec.rgb[1]); color.putDouble(c('Bl  '), spec.rgb[2]);
        fill.putObject(c('Clr '), c('RGBC'), color); layer.putObject(c('Type'), s('solidColorLayer'), fill);
        desc.putObject(c('Usng'), s('contentLayer'), layer); executeAction(c('Mk  '), desc, DialogModes.NO);
        var tint = parent.activeLayer; tint.name = spec.name; tint.grouped = true; tint.opacity = spec.opacity;
    }
    try {
        app.displayDialogs = DialogModes.NO; app.preferences.rulerUnits = Units.PIXELS;
        var source = new File(job.source);
        for (var i = 0; i < app.documents.length; i++) {
            try { if (app.documents[i].fullName.fsName === source.fsName) original = app.documents[i]; } catch (unsaved) {}
        }
        if (!original) { original = app.open(source); openedHere = true; }
        work = original.duplicate('儿童区配色研究');
        if (openedHere) { original.close(SaveOptions.DONOTSAVECHANGES); original = null; }
        var box = []; for (i = 0; i < 4; i++) box.push(UnitValue(job.crop[i], 'px'));
        work.crop(box); work.selection.deselect();
        for (i = 0; i < job.surfaces.length; i++) clippedColor(work, job.surfaces[i]);
        var options = new PhotoshopSaveOptions(); options.layers = true; options.embedColorProfile = true;
        work.saveAs(target, options, false, Extension.LOWERCASE); work.close(SaveOptions.DONOTSAVECHANGES); work = null;
        work = app.open(target);
        for (i = 0; i < job.surfaces.length; i++) {
            var check = findLayer(work, job.surfaces[i].name);
            if (check.kind !== LayerKind.SOLIDFILL || !check.grouped) throw Error('Clipped fill failed saved-file readback');
        }
        work.saveAs(png, new PNGSaveOptions(), true, Extension.LOWERCASE);
        return 'Reopened ' + work.width.as('px') + ' x ' + work.height.as('px') + ' px; verified ' + job.surfaces.length + ' clipped solid fills; groups ' + work.layerSets.length;
    } finally {
        if (work) work.close(SaveOptions.DONOTSAVECHANGES);
        if (openedHere && original) original.close(SaveOptions.DONOTSAVECHANGES);
        app.preferences.rulerUnits = oldUnits; app.displayDialogs = oldDialogs;
        if (previous) try { app.activeDocument = previous; } catch (inactive) {}
    }
}(LANDSCAPE_JOB));
