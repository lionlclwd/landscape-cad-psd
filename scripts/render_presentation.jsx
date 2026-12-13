#target photoshop
(function (job) {
    var previous = app.documents.length ? app.activeDocument : null;
    var oldDialogs = app.displayDialogs, oldUnits = app.preferences.rulerUnits;
    var doc = null, sources = {}, groups = {}, stage = 'preflight', started = new Date().getTime();
    var c = charIDToTypeID, s = stringIDToTypeID;
    var target = new File(job.output), preview = new File(job.preview), before = new File(job.before_png);
    if (target.exists || preview.exists || before.exists) throw Error('Use a fresh output location.');
    function color(hex) { var value = new SolidColor(); value.rgb.hexValue = hex; return value; }
    function points(xy) { return [xy[0]*72/job.dpi, xy[1]*72/job.dpi]; }
    function ring(coordinates, closed) {
        var part = new SubPathInfo(), knots = [];
        part.closed = closed; part.operation = ShapeOperation.SHAPEXOR;
        for (var i=0; i<coordinates.length; i++) {
            var knot = new PathPointInfo(); knot.kind = PointKind.CORNERPOINT;
            knot.anchor = points(coordinates[i]); knot.leftDirection = knot.anchor; knot.rightDirection = knot.anchor;
            knots.push(knot);
        }
        part.entireSubPath = knots; return part;
    }
    function shape(name, loops, hex, parent) {
        app.activeDocument = doc;
        var sub = []; for (var i=0; i<loops.length; i++) sub.push(ring(loops[i], true));
        var path = doc.pathItems.add('working', sub); path.select();
        var desc = new ActionDescriptor(), ref = new ActionReference(), layer = new ActionDescriptor();
        var fill = new ActionDescriptor(), rgb = new ActionDescriptor(), col = color(hex);
        ref.putClass(s('contentLayer')); desc.putReference(c('null'), ref);
        rgb.putDouble(c('Rd  '), col.rgb.red); rgb.putDouble(c('Grn '), col.rgb.green); rgb.putDouble(c('Bl  '), col.rgb.blue);
        fill.putObject(c('Clr '),c('RGBC'),rgb); layer.putObject(c('Type'),s('solidColorLayer'),fill);
        desc.putObject(c('Usng'),s('contentLayer'),layer); executeAction(c('Mk  '),desc,DialogModes.NO);
        var created = doc.activeLayer; created.name = name; created.move(parent, ElementPlacement.INSIDE); path.remove();
        return created;
    }
    function rectangle(name, x, y, w, h, hex) {
        return shape(name, [[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]], hex, groups.layout);
    }
    function text(name, contents, x, y, px, font, hex) {
        app.activeDocument = doc;
        var layer = groups.layout.artLayers.add(); layer.kind = LayerKind.TEXT; layer.name = name;
        layer.textItem.font = font; layer.textItem.contents = contents;
        layer.textItem.size = UnitValue(px*72/job.dpi, 'pt');
        layer.textItem.position = [UnitValue(x,'px'),UnitValue(y,'px')];
        layer.textItem.color = color(hex); layer.textItem.antiAliasMethod = AntiAlias.SHARP;
        return layer;
    }
    function raster(file, name, left, top, parent, cache) {
        var source = cache ? sources[file] : null;
        if (!source) { source = app.open(new File(file)); if(cache) sources[file]=source; }
        app.activeDocument = source;
        var sourceBounds = source.activeLayer.bounds, sourceX=sourceBounds[0].as('px'), sourceY=sourceBounds[1].as('px');
        var copied = source.activeLayer.duplicate(doc, ElementPlacement.PLACEATBEGINNING);
        if (!cache) source.close(SaveOptions.DONOTSAVECHANGES);
        app.activeDocument = doc; doc.activeLayer=copied; copied.name=name;
        var bounds = copied.bounds;
        copied.translate(UnitValue(Math.round(left)+sourceX-bounds[0].as('px'),'px'),
                         UnitValue(Math.round(top)+sourceY-bounds[1].as('px'),'px'));
        copied.move(parent,ElementPlacement.INSIDE); return copied;
    }
    function report() {
        var shapes=0, trees=groups.trees.artLayers.length, texts=0, ids=[];
        var kinds=['site','paving','landscape','planting','zones'];
        for (var i=0; i<kinds.length; i++) {
            var layers=doc.layerSets.getByName(job.groups[kinds[i]]).artLayers;
            for(var j=0;j<layers.length;j++) {
                if(layers[j].kind!==LayerKind.SOLIDFILL)throw Error('Expected editable solid fills');
                shapes++; ids.push(layers[j].name.split(' ')[0]);
            }
        }
        var layout=doc.layerSets.getByName(job.groups.layout).artLayers;
        for(i=0;i<layout.length;i++) if(layout[i].kind===LayerKind.TEXT)texts++;
        var locators=doc.pathItems.getByName('CAD_tree_centers').subPathItems.length;
        if(shapes!==job.objects.length || trees!==job.trees.length || locators!==trees)throw Error('Saved object count differs');
        if(doc.layerSets.getByName(job.groups.zones).visible)throw Error('Review frames became visible');
        return {width:doc.width.as('px'),height:doc.height.as('px'),dpi:doc.resolution,profile:doc.colorProfileName,
                native_vector_fills:shapes,individual_tree_layers:trees,tree_locators:locators,
                editable_text_layers:texts,groups:doc.layerSets.length,shape_ids:ids};
    }
    try {
        app.displayDialogs=DialogModes.NO; app.preferences.rulerUnits=Units.PIXELS;
        doc=app.documents.add(UnitValue(job.size[0],'px'),UnitValue(job.size[1],'px'),job.dpi,
                              '景观总平面 · A3 展示样稿',NewDocumentMode.RGB,DocumentFill.WHITE,1,BitsPerChannelType.EIGHT,job.profile);
        doc.activeLayer.name='纸面'; doc.selection.selectAll();doc.selection.fill(color('F7F6F0'));doc.selection.deselect();
        var order=['context','site','paving','landscape','planting','zones','texture','lines','shadows','trees','layout'];
        for(var n=0;n<order.length;n++){
            var key=order[n], group=doc.layerSets.add();group.name=job.groups[key];groups[key]=group;
            for(var j=0;j<job.objects.length;j++){
                var obj=job.objects[j];if(obj.group!==key)continue;
                stage='shape '+obj.handle;shape(obj.handle+' '+(obj.pattern||obj.source_layer),obj.loops,obj.color,group);
            }
            if(key==='zones')group.visible=false;
            for(j=0;j<job.plates.length;j++){
                var plate=job.plates[j];if(plate.group!==key)continue;
                stage='plate '+key;raster(plate.png,plate.name,plate.left,plate.top,group,false);
            }
            if(key==='context')group.opacity=55;
            if(key==='trees'){
                var locators=[];
                for(j=0;j<job.trees.length;j++){
                    var tree=job.trees[j], center=tree.center;
                    stage='tree '+tree.handle;
                    raster(tree.png,tree.handle+' 乔木示意',tree.left,tree.top,group,true);
                    locators.push(ring([[center[0]+tree.r,center[1]],center,[center[0],center[1]-tree.r]],false));
                }
                doc.pathItems.add('CAD_tree_centers',locators).deselect();
            }
        }
        for(var file in sources)if(sources.hasOwnProperty(file))sources[file].close(SaveOptions.DONOTSAVECHANGES);
        sources={};app.activeDocument=doc;stage='layout';
        text('主标题','景观总平面',160,205,70,'NotoSerifSC-Medium','293B35');
        text('副标题','LANDSCAPE MASTERPLAN',164,262,24,'ArialMT','64746A');
        text('版本标识','A3  /  展示样稿',3540,196,23,'NotoSansSC-Regular','64746A');
        text('出图日期','2026.12.10',3740,244,22,'ArialMT','64746A');
        rectangle('标题分隔线',160,312,3880,2,'9FA99C');
        rectangle('页脚分隔线',160,2600,3880,2,'B9BFB2');
        var legend=[['D1D3CE','铺装表现'],['A9BE91','CAD 种植面'],['6C854E','乔木示意'],['B6C4BE','景观设施']];
        for(var k=0;k<legend.length;k++){
            var x=160+k*530;
            rectangle('图例色块 '+k,x,2685,42,30,legend[k][0]);
            text('图例文字 '+k,legend[k][1],x+60,2714,23,'NotoSansSC-Regular','4D5C51');
        }
        text('比例说明','1:1000  @ A3',3320,2675,23,'ArialMT','46564D');
        for(k=0;k<5;k++)rectangle('比例尺 '+k,3320+k*100,2710,100,12,k%2?'F7F6F0':'46564D');
        rectangle('比例尺底线',3320,2721,500,1,'46564D');
        text('比例尺零点','0',3315,2760,20,'ArialMT','64746A');
        text('比例尺中点','20',3510,2760,20,'ArialMT','64746A');
        text('比例尺终点','50 m',3790,2760,20,'ArialMT','64746A');
        text('图面说明','乔木冠形与投影为图面表现，定位及符号冠径沿用 CAD。',160,2832,21,'NotoSansSC-Regular','758174');
        text('图号','LP-01',3850,2832,22,'ArialMT','64746A');
        stage='save';var options=new PhotoshopSaveOptions();options.layers=true;options.embedColorProfile=true;
        doc.saveAs(before,new PNGSaveOptions(),true,Extension.LOWERCASE);
        doc.saveAs(target,options,false,Extension.LOWERCASE);
        doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
        stage='reopen';doc=app.open(target);
        groups.trees=doc.layerSets.getByName(job.groups.trees);
        var result=report();result.elapsed_seconds=(new Date().getTime()-started)/1000;
        stage='export';doc.saveAs(preview,new PNGSaveOptions(),true,Extension.LOWERCASE);
        var receipt=new File(job.native_report);receipt.encoding='UTF-8';receipt.open('w');
        receipt.write('{"width":'+result.width+',"height":'+result.height+',"dpi":'+result.dpi+
                      ',"profile":"'+result.profile+'","native_vector_fills":'+result.native_vector_fills+
                      ',"individual_tree_layers":'+result.individual_tree_layers+',"tree_locators":'+result.tree_locators+
                      ',"editable_text_layers":'+result.editable_text_layers+',"groups":'+result.groups+
                      ',"elapsed_seconds":'+result.elapsed_seconds+'}');receipt.close();
        return 'Reopened '+result.width+'x'+result.height+'; '+result.native_vector_fills+' native fills; '+
               result.individual_tree_layers+' individual tree layers; '+result.editable_text_layers+' editable text layers; '+result.profile;
    } catch(error) { throw Error(stage+': '+error.message+' line '+error.line); }
    finally {
        for(var sourceFile in sources)if(sources.hasOwnProperty(sourceFile))try{sources[sourceFile].close(SaveOptions.DONOTSAVECHANGES);}catch(ignoreSource){}
        if(doc)doc.close(SaveOptions.DONOTSAVECHANGES);
        app.preferences.rulerUnits=oldUnits;app.displayDialogs=oldDialogs;
        if(previous)try{app.activeDocument=previous;}catch(ignorePrevious){}
    }
}(LANDSCAPE_JOB));
