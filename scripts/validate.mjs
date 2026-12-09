import { readFile, access, readdir } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import path from 'node:path';

const root=path.resolve('public');
const manifest=JSON.parse(await readFile(path.join(root,'data/showcases.json'),'utf8'));
const config=JSON.parse(await readFile(path.join(root,'data/site.json'),'utf8'));
const research=JSON.parse(await readFile(path.join(root,'data/research.json'),'utf8'));
const selection=JSON.parse(await readFile(new URL('./showcase-selection.json',import.meta.url),'utf8'));
const showcaseMetadata=JSON.parse(await readFile(new URL('./final-showcase-metadata.json',import.meta.url),'utf8'));
const errors=[];
const metadataPairs=Object.keys(showcaseMetadata).sort();
const selectedPairs=Array.isArray(selection.pairIds)?selection.pairIds:[];
if(selection.schemaVersion!==2)errors.push('Unsupported showcase selection schema');
if(!Array.isArray(selection.pairIds)||selectedPairs.some(id=>typeof id!=='string'||!metadataPairs.includes(id)))errors.push('Selection has invalid topic IDs');
if(new Set(selectedPairs).size!==selectedPairs.length)errors.push('Selection has duplicate topic IDs');
if(selectedPairs.length!==16||metadataPairs.length!==16)errors.push('The current showcase collection must contain 16 topics');
if(JSON.stringify([...selectedPairs].sort())!==JSON.stringify(metadataPairs))errors.push('Selection and showcase metadata must describe the same topics');
const expectedIds=new Set(selectedPairs.flatMap(pair=>['en','zh'].map(language=>`${pair}_${language}`)));
const seen=new Set();
const pairs=new Map();
async function localAsset(relative,context){
  if(typeof relative!=='string'||!relative||relative.startsWith('/')||/^(?:[a-z]+:)?\/\//i.test(relative)){errors.push(`${context}: expected a relative local asset`);return;}
  const file=path.resolve(root,relative);
  if(!file.startsWith(root+path.sep)){errors.push(`${context}: asset escapes public directory`);return;}
  try{await access(file);}catch{errors.push(`${context}: missing ${relative}`);}
}
if(!Array.isArray(manifest.items)||!manifest.items.length)throw new Error('The showcase collection must not be empty');
for(const item of manifest.items){
  if(seen.has(item.id))errors.push(`Duplicate showcase ${item.id}`);seen.add(item.id);
  for(const field of ['id','title','titleZh','description','descriptionZh','category','cover','url','previewUrl','previewSha256'])if(!item[field])errors.push(`${item.id}: missing ${field}`);
  if(!['en','zh'].includes(item.language))errors.push(`${item.id}: invalid deck language`);
  if(item.pairId){
    if(!pairs.has(item.pairId))pairs.set(item.pairId,new Set());
    const languages=pairs.get(item.pairId);
    if(languages.has(item.language))errors.push(`${item.pairId}: duplicate ${item.language} version`);
    languages.add(item.language);
  }
  if(!['3d','lab','photo','story'].includes(item.category))errors.push(`${item.id}: unknown category`);
  if(!Number.isInteger(item.pages)||item.pages<1)errors.push(`${item.id}: invalid page count`);
  await localAsset(item.cover,item.id);await localAsset(item.url,item.id);
  await localAsset(item.previewUrl,`${item.id} preview`);
  try{
    const preview=await readFile(path.resolve(root,item.previewUrl),'utf8');
    if(createHash('sha256').update(preview).digest('hex')!==item.previewSha256)errors.push(`${item.id}: preview SHA-256 mismatch`);
    if(/<link\b[^>]*fonts\.(?:googleapis|gstatic)\.com/i.test(preview))errors.push(`${item.id}: preview waits for external fonts`);
    for(const match of preview.matchAll(/(?:src|href)\s*=\s*["']([^"']+)["']/gi)){
      const value=match[1];if(/^(?:https?:|data:|blob:|#|javascript:)/.test(value))continue;
      await localAsset(path.posix.normalize(path.posix.join(path.posix.dirname(item.previewUrl),value.split(/[?#]/)[0])),`${item.id} preview`);
    }
  }catch(error){errors.push(`${item.id}: cannot inspect preview (${error.message})`);}
  try{
    const html=await readFile(path.resolve(root,item.url),'utf8');
    if(/(?:file:\/\/|\/mnt\/afs_|\/workspace\/)/.test(html))errors.push(`${item.id}: local execution path leaked into deck`);
    for(const match of html.matchAll(/(?:src|href)\s*=\s*["']([^"']+)["']/gi)){
      const value=match[1];if(/^(?:https?:|data:|blob:|#|javascript:)/.test(value))continue;
      const reference=path.posix.normalize(path.posix.join(path.posix.dirname(item.url),value.split(/[?#]/)[0]));
      await localAsset(reference,item.id);
    }
  }catch(error){errors.push(`${item.id}: cannot inspect deck (${error.message})`);}
}
for(const [id,languages] of pairs)if(languages.size!==2)errors.push(`${id}: missing English or Chinese deck`);
if(manifest.items.length!==32||pairs.size!==16)errors.push('The current showcase collection must contain 32 bilingual decks across 16 topics');
if(manifest.source?.count!==manifest.items.length)errors.push('Showcase source count does not match the collection');
if(manifest.source?.themeCount!==pairs.size)errors.push('Showcase themeCount does not match the selected topics');
if(manifest.source?.pageCount!==manifest.items.reduce((sum,item)=>sum+item.pages,0))errors.push('Showcase pageCount does not match the selected slides');
if(expectedIds.size!==seen.size||[...expectedIds].some(id=>!seen.has(id)))errors.push('Published showcases do not match scripts/showcase-selection.json');
for(const entry of await readdir(path.join(root,'demos'),{withFileTypes:true}))if(entry.isDirectory()&&!expectedIds.has(entry.name))errors.push(`Unselected showcase directory remains in public/demos: ${entry.name}`);
if(config.previewShowcaseIds!=null&&(!Array.isArray(config.previewShowcaseIds)||config.previewShowcaseIds.some(id=>typeof id!=='string')))errors.push('previewShowcaseIds: expected an array of case IDs');
for(const [key,value] of Object.entries(config.links||{})){
  if(value!==null&&value!=='')try{if(new URL(value).protocol!=='https:')errors.push(`${key}: release links must use https`);}catch{errors.push(`${key}: invalid release URL`);}
}
function object(value,context){
  if(!value||typeof value!=='object'||Array.isArray(value)){errors.push(`${context}: expected an object`);return {};}
  return value;
}
function list(value,context){
  if(!Array.isArray(value)||!value.length){errors.push(`${context}: expected a nonempty array`);return [];}
  return value;
}
function text(value,context){
  if(typeof value!=='string'||!value.trim())errors.push(`${context}: expected nonempty text`);
}
function texts(value,keys,context){for(const key of keys)text(value[key],`${context}.${key}`);}
function finite(value,context,min=0,max=Infinity){
  if(typeof value!=='number'||!Number.isFinite(value)||value<min||value>max)errors.push(`${context}: expected a finite number in [${min}, ${max}]`);
}
function httpsUrl(value,context){
  if(value===null||value===undefined||value==='')return;
  try{
    const url=new URL(value);
    if(typeof value!=='string'||url.protocol!=='https:'||!url.hostname||url.username||url.password)throw new Error();
  }catch{errors.push(`${context}: expected an absolute https URL without credentials`);}
}
function sourcePaths(value,context){
  if(typeof value==='string'&&/(?:file:\/\/|\/mnt\/afs_|\/workspace\/)/.test(value))errors.push(`${context}: local execution path leaked into research source`);
  else if(value&&typeof value==='object')for(const [key,entry] of Object.entries(value))sourcePaths(entry,`${context}.${key}`);
}
httpsUrl(config.canonicalUrl,'site.canonicalUrl');
httpsUrl(config.plannedCanonicalUrl,'site.plannedCanonicalUrl');

object(research,'research');
if(!Number.isInteger(research.schemaVersion)||research.schemaVersion<1)errors.push('research.schemaVersion: expected a positive integer');
text(research.title,'research.title');
sourcePaths(research,'research');
const publication=object(research.publication,'research.publication');
text(publication.status,'research.publication.status');
if(typeof publication.arxivSubmitted!=='boolean')errors.push('research.publication.arxivSubmitted: expected a boolean');
httpsUrl(publication.paperUrl,'research.publication.paperUrl');

const affiliations=new Set();
for(const [i,entry] of list(research.affiliations,'research.affiliations').entries()){
  const affiliation=object(entry,`research.affiliations[${i}]`);
  if(!Number.isInteger(affiliation.id)||affiliation.id<1)errors.push(`research.affiliations[${i}].id: expected a positive integer`);
  if(affiliations.has(affiliation.id))errors.push(`research.affiliations: duplicate id ${affiliation.id}`);
  affiliations.add(affiliation.id);text(affiliation.name,`research.affiliations[${i}].name`);
}
for(const [i,entry] of list(research.authors,'research.authors').entries()){
  const context=`research.authors[${i}]`,author=object(entry,context);
  text(author.name,`${context}.name`);
  const ids=list(author.affiliationIds,`${context}.affiliationIds`);
  if(new Set(ids).size!==ids.length)errors.push(`${context}.affiliationIds: duplicate affiliation reference`);
  for(const id of ids)if(!Number.isInteger(id)||!affiliations.has(id))errors.push(`${context}.affiliationIds: unknown affiliation ${id}`);
  for(const key of ['equalContribution','corresponding'])if(typeof author[key]!=='boolean')errors.push(`${context}.${key}: expected a boolean`);
  if(author.projectLeader!==undefined&&typeof author.projectLeader!=='boolean')errors.push(`${context}.projectLeader: expected a boolean`);
}
for(const key of ['abstract','summary','authorNotes'])texts(object(research[key],`research.${key}`),['en','zh'],`research.${key}`);
for(const key of ['contributions','methodSteps']){
  for(const [i,entry] of list(research[key],`research.${key}`).entries())texts(object(entry,`research.${key}[${i}]`),['titleEn','titleZh','bodyEn','bodyZh'],`research.${key}[${i}]`);
}
const dataset=object(research.dataset,'research.dataset');
texts(dataset,['name','sizeLabel','baseModel'],'research.dataset');
finite(dataset.modelParametersBillions,'research.dataset.modelParametersBillions');
const benchmark=object(research.benchmark,'research.benchmark');
text(benchmark.name,'research.benchmark.name');
for(const key of ['requests','scenarios'])if(!Number.isInteger(benchmark[key])||benchmark[key]<1)errors.push(`research.benchmark.${key}: expected a positive integer`);
for(const [i,entry] of list(benchmark.dimensions,'research.benchmark.dimensions').entries())texts(object(entry,`research.benchmark.dimensions[${i}]`),['key','nameEn','nameZh','descriptionEn','descriptionZh'],`research.benchmark.dimensions[${i}]`);
texts(object(benchmark.scoring,'research.benchmark.scoring'),['static','dynamic','perDeckTotal','aggregation','noteEn','noteZh'],'research.benchmark.scoring');

const results=object(research.results,'research.results');
const expectedColumns=['model','c','v','e','b','turns','total'];
const columns=list(results.columns,'research.results.columns');
if(JSON.stringify(columns.map(column=>column?.key))!==JSON.stringify(expectedColumns))errors.push(`research.results.columns: expected order ${expectedColumns.join(', ')}`);
for(const [i,column] of columns.entries())texts(object(column,`research.results.columns[${i}]`),['labelEn','labelZh'],`research.results.columns[${i}]`);
const groups=new Set();
for(const [i,entry] of list(results.groups,'research.results.groups').entries()){
  const group=object(entry,`research.results.groups[${i}]`);
  texts(group,['id','labelEn','labelZh'],`research.results.groups[${i}]`);
  if(groups.has(group.id))errors.push(`research.results.groups: duplicate id ${group.id}`);
  groups.add(group.id);
}
const resultRows=list(results.rows,'research.results.rows');
const resultModels=new Set();
for(const [i,entry] of resultRows.entries()){
  const context=`research.results.rows[${i}]`,row=object(entry,context);
  text(row.model,`${context}.model`);
  if(!groups.has(row.group))errors.push(`${context}.group: unknown group ${row.group}`);
  const identity=`${row.group}:${row.model}`;
  if(resultModels.has(identity))errors.push(`${context}: duplicate model in group ${identity}`);
  resultModels.add(identity);
  for(const key of ['c','v','e','b','total'])finite(row[key],`${context}.${key}`,0,100);
  finite(row.turns,`${context}.turns`);
}
texts(results,['captionEn','captionZh'],'research.results');
for(const lang of ['En','Zh'])for(const [i,note] of list(results[`notes${lang}`],`research.results.notes${lang}`).entries())text(note,`research.results.notes${lang}[${i}]`);
for(const [i,entry] of list(research.figures,'research.figures').entries())texts(object(entry,`research.figures[${i}]`),['id','captionEn','captionZh'],`research.figures[${i}]`);
for(const asset of ['paper/main-figure.webp','paper/main-figure.pdf','paper/teaser.webp','paper/teaser.pdf'])await localAsset(asset,'Research figure');

async function scan(dir){for(const entry of await readdir(dir,{withFileTypes:true})){const full=path.join(dir,entry.name);if(entry.isDirectory()){if(['_trace','runtime','node_modules','.git'].includes(entry.name))errors.push(`Private run directory in public: ${full}`);await scan(full);}else if(/(?:\.jsonl$|\.log$|^plan\.md$|^messages\.)/.test(entry.name))errors.push(`Private run artifact in public: ${full}`);}}
await scan(root);
if(errors.length){console.error(errors.join('\n'));process.exit(1);}
console.log(`Validated ${manifest.items.length} showcases, ${research.authors.length} authors, ${resultRows.length} research result rows, paper assets, release/canonical URLs, and public file boundaries.`);
