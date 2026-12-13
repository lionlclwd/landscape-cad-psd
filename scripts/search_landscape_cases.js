'use strict';

const localNames = {
  帝都:'北京', 甬城:'宁波', 杭城:'杭州', 姑苏:'苏州', 鹏城:'深圳', 羊城:'广州', 申城:'上海',
  蓉城:'成都', 山城:'重庆', 冰城:'哈尔滨', 津门:'天津', 狮城:'新加坡', 澳洲:'澳大利亚', 汉口:'武汉',
  美国纽约:'纽约', 香港特别行政区:'香港', 澳门特别行政区:'澳门', 加利福尼亚:'加州', bangkok:'曼谷', zumaia:'苏迈亚',
  denmark:'丹麦', 丹麦海岸:'丹麦', 艾瑟尔河:'荷兰', netherlands:'荷兰'
};
const lowerAreas = {苏州:['昆山','太仓','常熟'], 无锡:['江阴'], 嘉兴:['海宁','嘉善','乌镇','桐乡'],
  绍兴:['诸暨'], 湖州:['安吉'], 桂林:['阳朔'], 青岛:['平度'], 泉州:['晋江'], 镇江:['丹阳'], 泰州:['兴化'],
  承德:['滦平'], 运城:['万荣'], 晋中:['昔阳'], 红河:['弥勒'], 黔南:['瓮安'], 安大略:['多伦多'], 魁北克:['布罗萨德']};
const regionClusters = {华东:'上海 江苏 浙江 安徽 福建 江西 山东', 华北:'北京 天津 河北 山西 内蒙古',
  华南:'广东 广西 海南', 华中:'河南 湖北 湖南', 西南:'四川 贵州 云南 西藏 重庆', 西北:'陕西 甘肃 青海 宁夏 新疆',
  东北:'辽宁 吉林 黑龙江', 江浙沪:'江苏 浙江 上海', 长三角:'江苏 浙江 上海 安徽'};
const publicSources = {知末:'知末', znztv:'知末', mooool:'mooool', 木藕:'mooool', 官网:'官网', 谷德:'谷德', gooood:'谷德'};
const companies = {奥雅:'奥雅', 'l&a':'奥雅', aecom:'AECOM', 艾奕康:'AECOM', 山水比德:'山水比德','s.p.i':'山水比德',spi:'山水比德',土人:'土人设计',turenscape:'土人设计'};
const dateNames = {published:'发布',completed:'建成',designed:'设计'};
const datesFor = row => Object.entries(dateNames).filter(([key])=>row[key]).map(([key,label])=>label+' '+row[key]).join(' · ');
const keepIntent = new Set(['破除双波','低植留白','孤植落草','主次错落','开草贯通','长静段','花境局部增厚','硬边锁定','舒展克制']);
const normalize = text => text.normalize('NFKC').toLowerCase().replace(/[\s·•_丨|/]+/gu,'');

function readIntent(data, input) {
  const text = normalize(input);
  const names = {...publicSources,...companies};
  const found = Object.keys(names).filter(term => term==='spi' ? /\bspi\b/iu.test(input) : text.includes(term));
  const filters = mapping => [...new Set(found.map(term => mapping[term]).filter(Boolean))];
  const wanted = [], omitted = [], locations = [], covered = [];
  const matches = [];
  const locationText = text.replace(/香港置地|绿地香港|上海之窗|厦门白塘湾|苏州园林|青岛台东步行街|龙湖北城|中海东莞|珠海南福|烟台中海|雅居乐山/g,
    phrase => ({青岛台东步行街:'青岛',中海东莞:'东莞',珠海南福:'珠海',烟台中海:'烟台'}[phrase] || ''));
  for (const rule of data.rules) {
    const search = rule.section === '地区' ? locationText : text;
    for (const alias of [rule.label,...rule.terms]) {
      const key = normalize(alias);
      const index = search.indexOf(key);
      if (index >= 0) matches.push({rule, alias, start:index, end:index+key.length, key});
    }
  }
  matches.sort((left,right) => right.key.length - left.key.length || left.start - right.start);
  for (const match of matches) {
    const {rule,alias,start,end,key} = match;
    if (rule.section === '地区') {
      const city = localNames[alias] || localNames[key] || alias.replace(/市$/u,'');
      if (locations.some(item => item.key.includes(key))) continue;
      locations.push({area:rule.label,city,key});
    } else {
      if (covered.some(span => span.start <= start && span.end >= end && span.key !== key)) continue;
      covered.push(match);
    }
    if ([...wanted,...omitted].some(item => item.rule === rule)) continue;
    const denied = /(?:不要|不做|不用|别用|取消|去掉|排除|拒绝|别画|不想要|别加|不要用|不是)(?:画|做|再|加|用)?$/u.test(text.slice(0,start));
    const negative = denied && !(keepIntent.has(rule.label) && (rule.label === '破除双波' || /不要|别|不|禁止/u.test(alias)));
    (negative ? omitted : wanted).push(match);
  }
  wanted.sort((left,right) => data.sections.indexOf(left.rule.section)-data.sections.indexOf(right.rule.section) || left.start-right.start);
  const plants = Object.keys(data.species).filter(name => text.includes(name)).filter(name => !Object.keys(data.species).some(other => other !== name && other.includes(name) && text.includes(other) && !text.replaceAll(other,'').includes(name)));
  const excludedPlants = plants.filter(name => /(?:不用|不要|去掉|别种|不要种|不种|排除)$/u.test(text.slice(0,text.indexOf(name))));
  const clusters = Object.keys(regionClusters).filter(name => text.includes(name));
  const codes = text.match(/[almzstg]\d{1,12}/gu)?.map(code => code.toUpperCase()) || [];
  const year = !codes.length && text.match(/(?:19|20)\d{2}(?=年|建成|发布|设计时间|$)/u)?.[0];
  const dateField = /建成|竣工|完工/u.test(text) ? 'completed' : /设计时间|设计年份/u.test(text) ? 'designed' :
    /最新|近期|最近|发布|新案例/u.test(text) || year ? 'published' : '';
  const topic = text.replace(/土人设计|山水比德|奥雅设计|奥雅|艾奕康|aecom|l&a|turenscape|土人|s\.p\.i\.?|谷德设计网|谷德|gooood|mooool|木藕|官网|知末|最新|近期|最近|新案例|发布|建成|竣工|完工|设计时间|设计年份|(?:19|20)\d{2}年|[，,。；;]/gu,'');
  for (const alias of clusters) {
    if (locations.length) break;
    for (const rule of data.rules.filter(entry => entry.section === '地区' && regionClusters[alias].split(' ').includes(entry.label))) {
      wanted.unshift({rule,alias,key:alias});
    }
  }
  return {text, topic, year, dateField, wanted, omitted, locations, clusters, codes, companies:filters(companies), sources:filters(publicSources),
    plants:plants.filter(name => !excludedPlants.includes(name)), excludedPlants};
}

function queryStudy(data, input, filters = {}) {
  const intent = readIntent(data,input);
  const {wanted, omitted, text, topic, year, dateField, locations, clusters, codes, plants, excludedPlants} = intent;
  const lineStudy = /练线|线条|折线|曲线|直曲结合|曲直结合|弧直结合|直弧结合|直线(?:结合|加|配)?(?:倒角|弧线)|长短弧|长弧|现代(?:流线|正交|直线)/u.test(text);
  const projectQuery = /景观|园林|园路|庭院|草坪|林缘|地被|灌木|草灌|树池|种植|植床|花境|绿地|林岛|草皮|广场|公园|配植|树冠|绿岛|绿化|草地|龟背|草舌|开草|灌线|草边|植被|树组/u.test(text);
  if (lineStudy && !projectQuery && !codes.length && !locations.length && !plants.length && !intent.sources.length && !intent.companies.length) {
    return {intent:{...intent,wanted:[],omitted:[]}, direct:[],related:[],learned:[],constraints:[],unconfirmed:[],leads:[]};
  }
  const locationsOnly = locations.filter(place => place.city !== place.area || !locations.some(other => other.area === place.area && other.city !== place.city));
  const keywords = input.trim().split(/[\s，,；;]+/u).map(normalize).filter(Boolean);
  const specific = wanted.filter(hit => hit.rule.section !== '地区');
  const deniedTerms = new Set(omitted.flatMap(({rule}) => [rule.label, ...rule.terms].map(normalize)));
  const learned = (data.learned || []).filter(entry => entry.terms.some(term => {
    const key = normalize(term);
    return text.includes(key) && !deniedTerms.has(key);
  }));
  const namePart = locations.reduce((remainder,place)=>remainder.replaceAll(place.key,''),topic);
  const namedProject = !codes.length && topic.length>=4 && namePart.length>=2 && !wanted.some(hit=>hit.key===topic || hit.key===namePart) &&
    (data.cases.some(row=>normalize(row.title).includes(topic)) || data.directory?.some(entry=>normalize(entry.title).includes(topic)));
  const direct = [], related = [];
  for (const row of data.cases) {
    if (dateField && (!row[dateField] || year && !row[dateField].startsWith(year))) continue;
    if (filters.source && row.source !== filters.source || filters.company && row.company !== filters.company || filters.group && row.group !== filters.group) continue;
    if (intent.companies.length && !intent.companies.includes(row.company) || intent.sources.length && !intent.sources.includes(row.source)) continue;
    const locationMatch = place => row.area === place.area && (place.city === row.area || row.city === place.city ||
      lowerAreas[place.city]?.includes(row.city) || row.district===place.city || normalize(row.title).includes(place.key));
    if (locationsOnly.length && !locationsOnly.some(locationMatch)) continue;
    if (!locationsOnly.length && clusters.length && !clusters.some(term => regionClusters[term].split(' ').includes(row.area))) continue;
    const title = normalize(row.title);
    const body = normalize([row.kind,row.method,row.space,row.drawing,row.observation].join('，'));
    const explicit = codes.includes(row.code) || !codes.length && (text.length >= 2 && title.includes(text) || topic.length >= 2 && title.includes(topic));
    if (namedProject && !explicit) continue;
    if (codes.length && !explicit) continue;
    if (!explicit && (specific.length || plants.length) && ['L440','A50766'].includes(row.code)) continue;
    if (excludedPlants.some(name => body.includes(name)) || omitted.some(hit => hit.rule.refs.includes(row.code) || row.group === hit.rule.label || body.includes(hit.key))) continue;
    const reasons = [];
    let rank = explicit ? 1000 : 0;
    if (explicit) reasons.push('编号或题名');
    if (keywords.length && keywords.every(key => (title+'，'+body).includes(key))) {
      rank += 80;
      reasons.push('原词');
    }
    for (const name of plants) {
      if (body.includes(name)) { rank += 20; reasons.push(name); }
    }
    for (const {rule,key} of wanted) {
      if (rule.section === '地区') continue;
      if (rule.refs.includes(row.code)) { rank += 15; reasons.push('对读·'+rule.label); }
      else if (rule.section === '空间' && row.group === rule.label) { rank += 5; reasons.push('分类·'+rule.label); }
      if (body.includes(key) || title.includes(key)) { rank += 6; reasons.push('词·'+key); }
    }
    if (!rank && (specific.length || plants.length)) {
      if (locations.length || clusters.length) related.push({row, rank, reasons:['仅同地区，未命中具体做法']});
      continue;
    }
    if (!rank && text && !dateField && !(locations.length || clusters.length || intent.sources.length || intent.companies.length)) continue;
    if (!rank && !dateField && !locations.length && !clusters.length && topic.length>=2 && !/^(?:案例|项目|景观|作品|设计|景观设计|景观案例|设计案例|项目案例|全部案例|spi)$/u.test(topic) && !body.includes(topic)) continue;
    if (dateField) reasons.unshift(dateNames[dateField]+' '+row[dateField]);
    if (locations.length || clusters.length) reasons.unshift('同地');
    direct.push({row, rank, reasons});
  }
  direct.sort((left,right) => (dateField && right.row[dateField].localeCompare(left.row[dateField])) || right.rank-left.rank);
  const leads = [];
  if (!codes.length && !dateField && topic.length>=2 && !filters.group && !omitted.length && !excludedPlants.length) {
    const keys = topic.split(/的|与|和/u).filter(key=>key.length>=2);
    for (const entry of data.directory || []) {
      const source = entry.source==='谷德'?'谷德':'官网';
      if (entry.code || !keys.length || filters.source && filters.source!==source || intent.sources.length && !intent.sources.includes(source)) continue;
      const company = entry.source==='谷德'?entry.title.split(' / ').at(-1):entry.source;
      if (filters.company && !company.includes(filters.company) || intent.companies.length && !intent.companies.some(name=>company.includes(name))) continue;
      const title = normalize(entry.title);
      if (keys.every(key=>title.includes(key))) leads.push(entry);
      if (leads.length===8) break;
    }
  }
  const constraints = [...omitted.map(hit => hit.rule.label), ...excludedPlants];
  const unconfirmed = [...new Set([...specific.filter(hit => !direct.some(item => item.reasons.some(reason => reason.endsWith('·'+hit.rule.label) || reason === '词·'+hit.key))).map(hit => hit.rule.label),
    ...plants.filter(name => !direct.some(item => item.reasons.includes(name)))])];
  return {intent,direct,related,learned,constraints,unconfirmed,leads};
}

function readTables(content) {
  let section = '';
  const rows = [];
  for (const line of content.split(/\r?\n/)) {
    if (line.startsWith('## ')) section = line.slice(3);
    if (!line.startsWith('| ') || line.endsWith('对读 |') || line.endsWith('来源 |')) continue;
    rows.push({section, cells:line.slice(1,-1).split('|').map(cell => cell.trim())});
  }
  return rows;
}

function syncRules(data, content, notes) {
  const known = new Set(data.cases.map(row => row.code));
  const rules = readTables(content).map(({section,cells}) => {
    const [label,aliases,instruction,examples] = cells;
    const refs = examples === '—' ? [] : examples.split(/\s+/);
    if (cells.length !== 4 || !data.sections.includes(section) || !cells.every(Boolean) || refs.some(code => !known.has(code))) throw Error('提示词字段或对读编号错误：'+label);
    return {section,label,terms:aliases.split('、'),instruction,refs};
  });
  if (data.sections.some(section => !rules.some(rule => rule.section === section))) throw Error('提示词缺少分类');
  const learned = readTables(notes).map(({cells}) => {
    const [date,keys,scope,fact,action,check,source] = cells;
    if (cells.length !== 7 || !cells.every(Boolean) || !/^\d{4}-\d{2}-\d{2}$/.test(date) || !source.split(' ').every(code => known.has(code) || /^https:\/\/[^?\s@]+$/u.test(code))) throw Error('经验记录需含范围、验证和公开出处：'+keys);
    return {date,terms:keys.split('、'),scope,fact,action,check,source};
  });
  return {...data,rules,learned};
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {queryStudy,syncRules};
  if (require.main === module) {
    const fs = require('node:fs');
    const path = require('node:path');
    const folder = path.join(__dirname,'../references');
    const read = name => fs.readFileSync(path.join(folder,name),'utf8');
    const base = 'landscape-case-study';
    const data = syncRules(JSON.parse(read(base+'.json')),read('landscape-brief-prompts.md'),read('landscape-experience.md'));
    const args = process.argv.slice(2);
    if (args[0] === '--refresh') {
      const html = read(base+'.html');
      const start = '<script id="catalog" type="application/json">';
      const stop = '<'+'/script>\n<script id="engine">';
      const end = '<'+'/script>\n<script id="display">';
      if (!(html.indexOf(start) > 0 && html.indexOf(stop) > html.indexOf(start) && html.indexOf(end) > html.indexOf(stop))) throw Error('找不到离线页数据段');
      const packed = JSON.stringify(data).replaceAll('<','\\u003c');
      const view = html.slice(0,html.indexOf(start)) + start + packed + stop + fs.readFileSync(__filename,'utf8') + html.slice(html.indexOf(end));
      fs.writeFileSync(path.join(folder,base+'.html'),view,'utf8');
      console.log(`已更新离线页：${data.rules.length} 条提示、${data.learned.length} 条补充经验、${data.cases.length} 条来源。`);
    } else if (!args.length) {
      console.log('node scripts/search_landscape_cases.js "原话或案例编号" [--json]   |   --refresh 更新离线页');
    } else {
      const result = queryStudy(data,args.filter(arg => arg !== '--json').join(' '));
      const {intent,direct,related,constraints,learned,unconfirmed,leads} = result;
      const prompts = intent.wanted.map(hit => ({...hit.rule,matched:hit.alias}));
      const plants = intent.plants.map(name => ({name,...data.species[name]}));
      if (args.includes('--json')) {
        console.log(JSON.stringify({prompts,plants,constraints,unconfirmed,learned,leads,dateField:intent.dateField,count:direct.length,results:direct.slice(0,8),sameArea:direct.length ? [] : related.slice(0,3)},null,2));
      } else {
        for (const rule of prompts) console.log(`${rule.section}｜${rule.label}：${rule.instruction}`);
        if (plants.length) console.log('技能库候选，须核苗表和立地：', JSON.stringify(plants));
        if (constraints.length) console.log('禁用：'+constraints.join('、'));
        if (unconfirmed.length) console.log('本次没有对应依据：'+unconfirmed.join('、'));
        for (const record of learned) console.log(`经验｜${record.scope}：${record.fact} → ${record.action} 核查：${record.check} [${record.source}]`);
        console.log(direct.length ? `${direct.length} 条查词或对读候选，并非每条满足全部条件：` : '暂无直接记录；先按缺项补查，不把类比当实证。');
        for (const {row,reasons} of (direct.length ? direct.slice(0,5) : related.slice(0,2))) {
          console.log(`\n${row.code} ${row.city} / ${row.title} [${reasons.join('，')}] ${datesFor(row)} ${row.note}\n${row.kind} → ${row.method} → ${row.drawing} → ${row.space}\n图见：${row.observation} ${row.url}`);
        }
        for (const entry of leads) console.log(`待核题录｜${entry.source} · ${entry.title} · ${entry.status} ${entry.url}`);
      }
    }
  }
}
