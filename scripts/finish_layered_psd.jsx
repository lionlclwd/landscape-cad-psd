#target photoshop
(function (job) {
    var previous = app.documents.length ? app.activeDocument : null;
    var oldDialogs = app.displayDialogs, units = app.preferences.rulerUnits;
    var doc = null, stage = 'preflight', start = new Date().getTime();
    var target = new File(job.output), preview = new File(job.preview);
    var tick = start, timings = [];
    function mark(name) { var now = new Date().getTime(); timings.push(name+'='+((now-tick)/1000)); tick = now; }
    var fonts = {};
    function requireValue(test, message) { if (!test) throw Error(message); }
    function group(name) { return doc.layerSets.getByName(name); }
    function addText(item, parent) {
        var s = stringIDToTypeID, make = new ActionDescriptor(), ref = new ActionReference();
        var content = new ActionDescriptor(), pos = new ActionDescriptor(), style = new ActionDescriptor();
        ref.putClass(s('textLayer')); make.putReference(charIDToTypeID('null'),ref);
        content.putString(s('textKey'),item.text);
        content.putEnumerated(s('antiAlias'),s('antiAliasType'),s('antiAliasSharp'));
        pos.putUnitDouble(s('horizontal'),s('percentUnit'),item.x/job.size[0]*100);
        pos.putUnitDouble(s('vertical'),s('percentUnit'),item.y/job.size[1]*100);
        content.putObject(s('textClickPoint'),s('paint'),pos);
        var rgb = new ActionDescriptor(), value = parseInt(item.color,16);
        rgb.putDouble(s('red'),(value >> 16) & 255); rgb.putDouble(s('green'),(value >> 8) & 255);
        rgb.putDouble(s('blue'),value & 255);
        style.putObject(s('color'),s('RGBColor'),rgb);
        style.putString(s('fontPostScriptName'),fonts[item.font]);
        style.putUnitDouble(s('size'),s('pointsUnit'),item.pt);
        style.putInteger(s('tracking'),item.tracking || 0);
        style.putBoolean(s('autoKerning'),true);
        function setRun(key, descriptor) {
            var range = new ActionDescriptor(), list = new ActionList();
            range.putInteger(s('from'),0); range.putInteger(s('to'),item.text.length);
            range.putObject(s(key),s(key),descriptor); list.putObject(s(key+'Range'),range);
            content.putList(s(key+'Range'),list);
        }
        setRun('textStyle',style);
        var paragraph = new ActionDescriptor();
        paragraph.putEnumerated(s('align'),s('alignmentType'),s(item.align || 'left'));
        setRun('paragraphStyle',paragraph);
        make.putObject(s('using'),s('textLayer'),content);
        executeAction(s('make'),make,DialogModes.NO);
        var layer = doc.activeLayer;
        if (item.rotate_deg) layer.rotate(item.rotate_deg, AnchorPosition.MIDDLECENTER);
        if (layer.parent.typename !== 'LayerSet' || layer.parent.name !== parent.name) layer.move(parent,ElementPlacement.INSIDE);
        if (layer.name !== (item.name || item.text)) layer.name = item.name || item.text;
    }
    function report(parent, stats) {
        for (var i = 0; i < parent.layers.length; i++) {
            var layer = parent.layers[i];
            if (layer.typename === 'LayerSet') { stats.groups++; report(layer, stats); }
            else if (layer.kind === LayerKind.SOLIDFILL) stats.shapes++;
            else if (layer.kind === LayerKind.TEXT) stats.texts++;
            else if (layer.kind === LayerKind.CURVES) stats.adjustments = (stats.adjustments || 0) + 1;
            else stats.pixels++;
        }
    }
    try {
        app.displayDialogs = DialogModes.NO; app.preferences.rulerUnits = Units.PIXELS;
        requireValue(!target.exists && !preview.exists, 'Choose a fresh output path');
        // Resolve every font before mutating the staging document. A PSD cannot embed its live fonts.
        for (var ti = 0; ti < job.texts.length; ti++) {
            var key = job.texts[ti].font;
            if (!fonts[key]) fonts[key] = app.fonts.getByName(key).postScriptName;
        }
        stage = 'open staged stack'; doc = app.open(new File(job.stage));
        mark('open');
        var labels = doc.layerSets.add(); labels.name = job.type_group;
        stage = 'typeset';
        for (ti = 0; ti < job.texts.length; ti++) addText(job.texts[ti], labels);
        mark('typeset');
        if (job.branch_links) {
            for (var li=0; li<job.branch_links.length; li++) {
                var pair=job.branch_links[li];
                group(pair.group).artLayers.getByName(pair.tree).link(group(job.branch_group).artLayers.getByName(pair.branch));
            }
            mark('links');
        }
        if (job.native_insets) {
            stage='native detail views';
            var insetGroup=group(job.native_insets[0].group), furniture=group(job.native_insets[0].layout);
            var northGroup = job.north_arrow && job.north_arrow.group ? group(job.north_arrow.group) : null;
            if (northGroup) northGroup.visible = false;
            insetGroup.visible=false; furniture.visible=false; labels.visible=false;
            var mapCopy=null, tile=null;
            try {
                app.activeDocument=doc; mapCopy=doc.duplicate('Plan view',true);
                for (var vi=0;vi<job.native_insets.length;vi++) {
                    var info=job.native_insets[vi], box=info.box, dest=info.dest;
                    app.activeDocument=mapCopy; tile=mapCopy.duplicate('Inset',true);
                    tile.crop(box); tile.resizeImage(UnitValue((box[2]-box[0])*info.zoom,'px'),
                        UnitValue((box[3]-box[1])*info.zoom,'px'),null,ResampleMethod.BICUBIC);
                    tile.crop([0,0,dest[2],dest[3]]);
                    tile.saveAs(new File(info.file),new PNGSaveOptions(),true,Extension.LOWERCASE);
                    tile.activeLayer.isBackgroundLayer=false;
                    var inserted=tile.activeLayer.duplicate(doc,ElementPlacement.PLACEATBEGINNING);
                    tile.close(SaveOptions.DONOTSAVECHANGES); tile=null; app.activeDocument=doc;
                    var replaced=insetGroup.artLayers.getByName(info.name);
                    inserted.move(replaced,ElementPlacement.PLACEBEFORE); replaced.remove(); inserted.name=info.name;
                    inserted.translate(UnitValue(dest[0]-inserted.bounds[0].as('px'),'px'),
                                       UnitValue(dest[1]-inserted.bounds[1].as('px'),'px'));
                }
            } finally {
                if (tile) tile.close(SaveOptions.DONOTSAVECHANGES);
                if (mapCopy) mapCopy.close(SaveOptions.DONOTSAVECHANGES);
                app.activeDocument=doc; insetGroup.visible=true; furniture.visible=true; labels.visible=true;
                if (northGroup) northGroup.visible=true;
            }
            mark('insets');
        }
        if (job.document_title) doc.info.title = job.document_title;
        if (job.caption) doc.info.caption = job.caption;
        // Layer visibility changes also force Photoshop to regenerate the staged composite.
        labels.visible = false; labels.visible = true;
        stage = 'native save';
        var options = new PhotoshopSaveOptions(); options.layers = true; options.embedColorProfile = true;
        var png = new PNGSaveOptions(); png.compression = 1; png.interlaced = false;
        var proofPng = new PNGSaveOptions();
        proofPng.compression = job.proof_png_compression === 0 ? 0 : 1;
        proofPng.interlaced = false;
        function saveProof(path) {
            var file = new File(path);
            var settings = file.parent.fsName === preview.parent.fsName ? png : proofPng;
            doc.saveAs(file, settings, true, Extension.LOWERCASE);
        }
        var doReopen = (job.reopen_in_ps !== false);
        var doEditProbe = (job.run_edit_probe !== false);
        if (job.before) {
            saveProof(job.before);
            mark('proof');
        }
        doc.saveAs(target, options, false, Extension.LOWERCASE);
        mark('save');
        if (!doReopen) {
            stage = 'export fast composite';
            doc.saveAs(preview, png, true, Extension.LOWERCASE);
            mark('export');
            doc.close(SaveOptions.DONOTSAVECHANGES); doc = null;
            return 'Saved native PSD and exported composite (fast profile). '+timings.join(', ');
        }
        doc.close(SaveOptions.DONOTSAVECHANGES); doc = null;
        stage = 'reopen saved PSD'; doc = app.open(target);
        mark('reopen');
        requireValue(Math.abs(doc.width.as('px')-job.size[0]) < 0.01 && Math.abs(doc.height.as('px')-job.size[1]) < 0.01, 'Wrong pixel dimensions');
        requireValue(Math.abs(doc.resolution-job.dpi) < 0.01 && doc.colorProfileName === job.profile, 'Wrong print resolution or profile');
        var stats = { groups: 0, shapes: 0, texts: 0, pixels: 0 }, checkedCount = false;
        if (job.staged_layer_count) {
            var countRef = new ActionReference(), prop = stringIDToTypeID('numberOfLayers');
            countRef.putProperty(charIDToTypeID('Prpr'),prop);
            countRef.putEnumerated(charIDToTypeID('Dcmn'),charIDToTypeID('Ordn'),charIDToTypeID('Trgt'));
            var e = job.expected;
            checkedCount = executeActionGet(countRef).getInteger(prop) === e.shapes+e.texts+e.pixels+(e.adjustments || 0)+2*e.groups;
        }
        if (!checkedCount) {
            report(doc, stats);
            for (var kind in stats) if (stats.hasOwnProperty(kind)) requireValue(stats[kind] === job.expected[kind], 'Mismatch in '+kind+': '+stats[kind]);
        }
        var trees = job.tree_count ? group(job.tree_group) : null, zones = job.review_group ? group(job.review_group) : null;
        var tones = job.crown_tones || [], curveLayers = [];
        if (trees) requireValue(trees.artLayers.length === job.tree_count + tones.length, 'Wrong individual tree count');
        var groupsToTest = job.tree_groups || {};
        for (var treeGroup in groupsToTest) if (groupsToTest.hasOwnProperty(treeGroup)) {
            var tier = group(treeGroup);
            requireValue(tier.artLayers.length === groupsToTest[treeGroup] + tones.length, 'Wrong crown count in '+treeGroup);
            for (var ci=0; ci<tones.length; ci++) {
                var curve = tier.artLayers.getByName(tones[ci]);
                requireValue(tier.blendMode === BlendMode.NORMAL && curve.visible && curve.kind === LayerKind.CURVES,
                             'Expected isolated editable crown curves: '+treeGroup);
                curveLayers.push(curve);
            }
            if (!trees) trees = tier;
        }
        if (zones) requireValue(!zones.visible, 'Review geometry is visible');
        if (job.branch_links) {
            for (li=0;li<job.branch_links.length;li++) {
                pair=job.branch_links[li];
                var linked=group(job.branch_group).artLayers.getByName(pair.branch).linkedLayers;
                var found=false;
                for (var lk=0;lk<linked.length;lk++) if (linked[lk].name===pair.tree) found=true;
                requireValue(found,'White branch is detached from its source crown: '+pair.tree);
            }
        }
        for (var pi = 0; pi < job.paths.length; pi++) {
            var path = job.paths[pi];
            requireValue(doc.pathItems.getByName(path.name).subPathItems.length === (path.count === undefined ? path.lines.length : path.count), 'Incorrect saved path');
        }
        labels = group(job.type_group);
        for (ti = 0; ti < job.texts.length; ti++) {
            var item = job.texts[ti], textLayer = labels.artLayers.getByName(item.name || item.text);
            requireValue(textLayer.textItem.contents === item.text && textLayer.textItem.font === item.font, 'Type substitution: '+item.text);
            if (item.box) {
                var b = textLayer.bounds, guard = item.box;
                for (var p = 0; p < 4; p++) requireValue(p < 2 ? b[p].as('px') >= guard[p]-2 : b[p].as('px') <= guard[p]+2, 'Type exceeds allocated box: '+item.text);
            }
        }
        mark('inspect');
        stage = 'export reopened composite'; doc.saveAs(preview, png, true, Extension.LOWERCASE);
        mark('export');
        var ranProofs = false;
        var singleGroupProofs = [job.light_proof, job.crown_shadow_proof, job.finish_proof, job.focus_proof, job.shrubs_proof, job.surroundings_proof];
        for (var si=0;si<singleGroupProofs.length;si++) {
            var proof = singleGroupProofs[si];
            if (!proof) continue;
            stage = 'proof of visible layer group '+proof.group;
            var proofGroup = group(proof.group);
            requireValue(proofGroup.visible,'Hidden group: '+proof.group);
            proofGroup.visible=false;
            try { saveProof(proof.file); }
            finally { proofGroup.visible=true; }
            ranProofs = true;
        }
        if (job.crown_tone_proof) {
            stage = 'proof of editable crown curves';
            try {
                for (ci=0; ci<curveLayers.length; ci++) curveLayers[ci].visible = false;
                saveProof(job.crown_tone_proof.file);
            } finally {
                for (ci=0; ci<curveLayers.length; ci++) curveLayers[ci].visible = true;
            }
            ranProofs = true;
        }
        if (job.overlay_proof) {
            stage = 'verify native lawn Overlay';
            var lawn=group(job.overlay_proof.group);
            requireValue(lawn.visible && lawn.artLayers.length>0,'Missing lawn Overlay');
            for (var li=0;li<lawn.artLayers.length;li++)
                requireValue(lawn.artLayers[li].blendMode===BlendMode.OVERLAY,'Incorrect lawn blend mode');
            lawn.visible=false;
            try { saveProof(job.overlay_proof.file); }
            finally { lawn.visible=true; }
            ranProofs = true;
        }
        if (job.lawn_base_proof) {
            stage = 'proof of continuous turf without detail overlays';
            var turf = group(job.lawn_base_proof.group);
            requireValue(turf.visible && turf.artLayers.length===1 && turf.artLayers[0].blendMode===BlendMode.OVERLAY,
                         'Expected one visible continuous turf Overlay');
            if (job.overlay_proof) lawn.visible=false;
            turf.visible=false;
            try { saveProof(job.lawn_base_proof.file); }
            finally {
                turf.visible=true;
                if (job.overlay_proof) lawn.visible=true;
            }
            ranProofs = true;
        }
        if (job.reference_detail_proof) {
            stage = 'proof of reference detail layers';
            var switched = [];
            try {
                for (var di=0;di<job.reference_detail_proof.groups.length;di++) {
                    var detailGroup=group(job.reference_detail_proof.groups[di]);
                    requireValue(detailGroup.visible,'Hidden reference detail group');
                    detailGroup.visible=false;
                    switched.push(detailGroup);
                }
                saveProof(job.reference_detail_proof.file);
            } finally {
                for (var dj=0;dj<switched.length;dj++) switched[dj].visible=true;
            }
            ranProofs = true;
        }
        if (job.linework_proof) {
            stage = 'proof of plan linework';
            var inks = job.linework_proof.groups, disabled = [];
            try {
                for (var k=0;k<inks.length;k++) {
                    var inkGroup = group(inks[k]);
                    requireValue(inkGroup.visible, 'Hidden linework: '+inks[k]);
                    inkGroup.visible = false; disabled.push(inkGroup);
                }
                saveProof(job.linework_proof.file);
            } finally {
                for (var k=0;k<disabled.length;k++) disabled[k].visible=true;
            }
            ranProofs = true;
        }
        if (job.native_shadow_proof) {
            stage = 'proof of native crown layer effects';
            var effectHandles = job.native_shadow_proof.handles;
            var effectsToHide = {};
            for (var i = 0; effectHandles && i < effectHandles.length; i++) effectsToHide[effectHandles[i]] = true;
            function hideCrownEffects() {
                for (var key in groupsToTest) if (groupsToTest.hasOwnProperty(key)) {
                    var crowns = group(key).artLayers;
                    for (var j = tones.length; j < crowns.length; j++) {
                        if (effectHandles && !effectsToHide[crowns[j].name.split(' ')[0]]) continue;
                        doc.activeLayer = crowns[j];
                        executeAction(stringIDToTypeID('disableLayerStyle'), undefined, DialogModes.NO);
                    }
                }
            }
            var previousState = doc.activeHistoryState;
            try {
                doc.suspendHistory('Check crown shadows', 'hideCrownEffects()');
                saveProof(job.native_shadow_proof.file);
            } finally {
                doc.activeHistoryState = previousState;
            }
            ranProofs = true;
        }
        if (ranProofs) mark('proofs');
        if (!doEditProbe) {
            return 'Reopened PSD, native layer count and typography verified (balanced profile). '+timings.join(', ');
        }
        // Edit in memory after export. Closing without saving protects the actual deliverable.
        stage = 'editability test';
        var textTest = labels.artLayers[0]; textTest.textItem.contents = '校样'; requireValue(textTest.textItem.contents === '校样', 'Text edit failed');
        if (trees) {
            var tree = trees.artLayers[tones.length];
            doc.activeLayer = tree;
            // Photoshop trims transparent padding on the first move. Measure from the trimmed bounds.
            tree.translate(UnitValue(-1,'px'),UnitValue(0,'px'));
            var initialBounds = tree.bounds;
            var cx = (initialBounds[0].as('px') + initialBounds[2].as('px'))/2;
            var cy = (initialBounds[1].as('px') + initialBounds[3].as('px'))/2;
            tree.translate(UnitValue(7,'px'),UnitValue(0,'px'));
            var moved = tree.bounds;
            var dx = (moved[0].as('px') + moved[2].as('px'))/2 - cx;
            var dy = (moved[1].as('px') + moved[3].as('px'))/2 - cy;
            requireValue(Math.abs(dx-7) <= 0.51 && Math.abs(dy) <= 0.51, 'Tree translation failed: '+dx+', '+dy);
        }
        if (job.edit_shape) {
            var vector = group(job.edit_shape.group).artLayers.getByName(job.edit_shape.name);
            requireValue(vector.kind === LayerKind.SOLIDFILL, 'Editable fill missing');
            doc.activeLayer = vector;
            var c=charIDToTypeID, s=stringIDToTypeID, cmd=new ActionDescriptor(), ref=new ActionReference(), fill=new ActionDescriptor(), rgb=new ActionDescriptor();
            ref.putEnumerated(s('contentLayer'),c('Ordn'),c('Trgt')); cmd.putReference(c('null'),ref);
            rgb.putDouble(c('Rd  '),249); rgb.putDouble(c('Grn '),27); rgb.putDouble(c('Bl  '),153);
            fill.putObject(c('Clr '),c('RGBC'),rgb); cmd.putObject(c('T   '),s('solidColorLayer'),fill); executeAction(c('setd'),cmd,DialogModes.NO);
            if(job.edit_shape.sample){
                var loc=job.edit_shape.sample;
                var sampled=doc.colorSamplers.add([UnitValue(loc[0],'px'),UnitValue(loc[1],'px')]);
                var actual=sampled.color.rgb;
                requireValue(actual.red>230 && actual.green<60 && actual.blue>115,'Fill recolor did not reach the test pixel');sampled.remove();
            }
        }
        mark('edit');
        return 'Reopened PSD, native layer count and edit probes passed. '+timings.join(', ');
    } catch (error) { throw Error(stage+' / '+error.message+' line '+error.line); }
    finally {
        if (doc) try { doc.close(SaveOptions.DONOTSAVECHANGES); } catch (ignored) {}
        app.preferences.rulerUnits = units; app.displayDialogs = oldDialogs;
        if (previous) try { app.activeDocument = previous; } catch (ignoredPrevious) {}
    }
}(LANDSCAPE_JOB));
