import './style.css';
import { createShowcaseGallery } from './gallery.js';
import { site, research } from './project-data.js';
import '@fontsource-variable/dm-sans';
import '@fontsource/ibm-plex-mono/latin-400.css';

const $ = s => document.querySelector(s);
const english = new Map([...document.querySelectorAll('[data-i18n]')].map(el=>[el.dataset.i18n,el.innerHTML]));
const chinese = {
  navMotivation:'动机',navAbstract:'摘要',navMethod:'方法',navExplore:'案例',navResources:'开源资源 ↗',
  abstractTitle:'摘要',motivationTitle:'一张截图，无法呈现完整的体验。',
  motivationIntro:'演示应同时通过视觉外观与动态行为来解释想法。Code2LiveDeck 生成可执行的 HTML 演示，让动画和交互成为内容的一部分，再通过浏览器执行验证它们是否真正有效。',
  figurePdf:'矢量 PDF ↗',methodTitle:'LiveDeck：学习完整创作过程。',
  showcaseTitle:'读懂想法，<br/>再亲手探索。',showcaseDescription:'同一个想法，两种语言。随滚动进入视野，演示自然动起来。',
  allLanguages:'中英双语',
  sceneLabel:'交互概念演示',modeSpace:'空间',modeSignal:'信号',modeFlow:'流动',replay:'重播',energy:'表现力',
  resourcesTitle:'论文、代码与开源资源。',resourcesDescription:'阅读论文，探索已开放的项目资源。',citationTitle:'引用',copyCitation:'复制 BibTeX',footerText:'智能体驱动的动态演示生成。',
  demoLabel:'实时交互案例',demoInstructions:'使用演示中的控件进行探索',demoLoading:'正在打开演示…',figureZoom:'放大'
};
let language='en', items=[], deckLanguage='all';
let scene, sceneLoading=false, heroVisible=true, currentFigure, currentDemo, demoTrigger, figureTrigger;
const hero=document.querySelector('.paper-hero');
let settleHero;
const heroWarmupReady=new Promise(resolve=>{settleHero=resolve;});
const heroWarmupDeadline=setTimeout(settleHero,1800);
const motionPreference=matchMedia('(prefers-reduced-motion: reduce)');
let playing=!motionPreference.matches;
const tr=(en,zh)=>language==='zh'?zh:en;
const field=(item,prefix)=>item[`${prefix}${language==='zh'?'Zh':'En'}`];
const safeUrl=url=>{if(!url)return null;try{const p=new URL(url);return p.protocol==='https:'?p.href:null;}catch{return null;}};
const assetUrl=path=>new URL(path,document.baseURI).href;
const element=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text!=null)el.textContent=text;return el;};
const categories={'3d':['Spatial','空间场景'],lab:['Experiments','交互实验'],photo:['Image × code','图像 × 代码'],story:['Stories','视觉叙事']};
const categoryName=key=>categories[key]?.[language==='zh'?1:0]||key;
const icons={paper:'<path d="M7 3h7l4 4v14H7zM14 3v5h5M10 12h5M10 16h5"/>',code:'<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-3-13-2 20"/>',dataset:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',models:'<path d="m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7 4l10 6v5"/>',benchmark:'<path d="M4 20h16M7 16V9m5 7V4m5 12v-5"/>'};
const resourceTypes=[{key:'paper',nameEn:'Paper',nameZh:'论文',detailEn:'arXiv preprint',detailZh:'arXiv 论文'},{key:'code',nameEn:'Code',nameZh:'代码',detailEn:'GitHub repository',detailZh:'GitHub 代码仓库'},{key:'dataset',nameEn:'Dataset',nameZh:'数据集',detailEn:'LiveDeck-SFT-8k',detailZh:'LiveDeck-SFT-8k'},{key:'models',nameEn:'Models',nameZh:'模型',detailEn:'Hugging Face',detailZh:'Hugging Face'},{key:'benchmark',nameEn:'Benchmark',nameZh:'评测基准',detailEn:'LiveDeckBench',detailZh:'LiveDeckBench'}];
function icon(key){const el=element('span','resource-icon');el.setAttribute('aria-hidden','true');el.innerHTML=`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">${icons[key]}</svg>`;return el;}
function renderResources(){
  $('#resource-grid').replaceChildren();$('#hero-resources').replaceChildren();
  resourceTypes.forEach(resource=>{
    const url=safeUrl(site.links?.[resource.key]);
    const card=element(url?'a':'article',`resource-card${url?' available':''}`);
    const pill=element(url?'a':'span',`resource-pill${url?' available':''}`);
    for(const node of [card,pill])if(url){node.href=url;node.target='_blank';node.rel='noopener noreferrer';}
    card.append(icon(resource.key),element('h3','resource-name',field(resource,'name')),element('p','resource-detail',field(resource,'detail')),element('span','coming-soon',url?tr('Explore resource ↗','访问资源 ↗'):tr('Coming soon','即将开放')));
    const smallIcon=icon(resource.key);smallIcon.className='';
    pill.append(smallIcon,element('span','',field(resource,'name')));if(!url)pill.append(element('small','',tr('Coming soon','即将开放')));
    $('#resource-grid').append(card);$('#hero-resources').append(pill);
  });
  const live=element('a','resource-pill live');live.href='#showcase';live.append(element('span','','▶'),document.createTextNode(tr('Live showcases','体验案例')));$('#hero-resources').append(live);
  $('#citation-block').hidden=!site.citation;if(site.citation)$('#citation').textContent=site.citation;
}
function renderAuthors(){
  $('#author-list').replaceChildren();$('#affiliation-list').replaceChildren();
  (research.authors||[]).forEach(author=>{
    const url=safeUrl(author.url), entry=element(url?'a':'span','author',author.name);
    if(url){entry.href=url;entry.target='_blank';entry.rel='noopener noreferrer';}
    const mark=`${author.affiliationIds.join(',')}${author.equalContribution?'*':''}${author.corresponding?'†':''}${author.projectLeader?'‡':''}`;
    entry.append(element('sup','',mark));$('#author-list').append(entry);
  });
  (research.affiliations||[]).forEach(a=>{const entry=element('span');entry.append(element('sup','',a.id),document.createTextNode(` ${a.name}`));$('#affiliation-list').append(entry);});
  $('#author-notes').textContent=research.authorNotes?.[language]||'';
}
function renderResearch(){
  if(!research.abstract)return;
  $('#abstract-text').textContent=research.abstract[language];
  $('#method-summary').textContent=tr(
    'LiveDeck learns from complete authoring trajectories with browser feedback. Stage-local OPSD uses revised HTML to improve earlier generation and revision decisions.',
    'LiveDeck 从带有浏览器反馈的完整创作轨迹中学习，并通过阶段局部 OPSD，将修订后的 HTML 所包含的知识传递到更早的生成与修订决策中。'
  );
  $('#teaser-caption').textContent=tr(
    'Browser execution reveals animations and interactions that static screenshots cannot verify.',
    '浏览器执行能够验证静态截图无法观察的动画与交互。'
  );
  $('#method-caption').textContent=tr(
    'Browser-feedback trajectories, trajectory SFT, and stage-local OPSD form the LiveDeck authoring framework; LiveDeckBench evaluates visual quality and runtime behavior.',
    'LiveDeck 结合浏览器反馈轨迹、轨迹 SFT 与阶段局部 OPSD；LiveDeckBench 同时评估视觉质量和运行时行为。'
  );
  renderAuthors();
}
const gallery=createShowcaseGallery($('#showcase-grid'),{onOpen:openDemo,onPlayingChange:updateGalleryPlayLabel,warmupReady:heroWarmupReady});
function updateGalleryPlayLabel(autoplay=gallery.isPlaying()){
  const label=autoplay?tr('Pause previews','暂停预览'):tr('Play previews','播放预览');
  $('#gallery-play').dataset.playing=String(autoplay);
  $('#gallery-play').setAttribute('aria-label',label);
  $('.gallery-play-label').textContent=label;
  $('.gallery-play-glyph').textContent=autoplay?'Ⅱ':'▷';
  $('[data-i18n=showcaseDescription]').textContent=autoplay?tr('One idea, two languages. Live previews play as you scroll.','同一个想法，两种语言。随滚动进入视野，演示自然动起来。'):tr('One idea, two languages. Open either edition to explore every interaction.','同一个想法，两种语言。点击任一版本，进入完整的交互演示。');
}
$('#gallery-play').addEventListener('click',()=>gallery.setPlaying(!gallery.isPlaying()));
function renderGallery(){
  const {deckCount,topicCount}=gallery.render({items,language,deckLanguage});
  $('#collection-count').textContent=tr(`${topicCount} TOPICS · ${deckCount} PRESENTATIONS`,`${topicCount} 个主题 · ${deckCount} 份演示`);
  $('.collection-note').textContent=tr('Showcases generated by a Qwen3.8-27B checkpoint fine-tuned on our SFT\u00a0data.','案例由使用我们 SFT 数据微调的 Qwen3.8-27B 检查点生成。');
  updateGalleryPlayLabel();
}
document.querySelectorAll('[data-deck-language]').forEach(button=>button.addEventListener('click',()=>{deckLanguage=button.dataset.deckLanguage;document.querySelectorAll('[data-deck-language]').forEach(b=>{b.classList.toggle('active',b===button);b.setAttribute('aria-pressed',String(b===button));});renderGallery();}));

function syncScene(){if($('#demo-dialog').open||$('#figure-dialog').open)gallery.stopPreview();const active=playing&&heroVisible&&!$('#demo-dialog').open&&!$('#figure-dialog').open&&!document.hidden;scene?.setPlaying(active);$('.paper-hero').dataset.playing=String(active);}
function updatePlayLabel(){
  $('#play-glyph').textContent=playing?'Ⅱ':'▷';$('#play-label').textContent=playing?tr('Pause','暂停'):tr('Play','播放');
  $('#scene-play').setAttribute('aria-label',playing?tr('Pause animation','暂停动画'):tr('Play animation','播放动画'));$('#scene-play').setAttribute('aria-pressed',String(!playing));$('.live-indicator').style.opacity=playing?'1':'.35';syncScene();
}
function fallback(){
  scene?.dispose();scene=null;
  hero.dataset.renderer='preview';
  $('#hero-canvas').dataset.stageState='preview';
  syncScene();
}
async function startScene(){
  if(scene||sceneLoading)return;
  sceneLoading=true;
  try {
    const {initHero}=await import('./hero.js');
    scene=initHero($('#hero-canvas'));
    scene.setPlaying(playing);
    scene.setEnergy(Number($('#energy').value)/100);
    scene.setMode($('[data-mode].active').dataset.mode);
    hero.dataset.renderer='webgl';
    syncScene();
  } catch(error) {
    console.warn('3D stage unavailable; continuing with the lightweight scene:',error.message);
    fallback();
  } finally {
    sceneLoading=false;clearTimeout(heroWarmupDeadline);settleHero();
  }
}
$('#hero-canvas').addEventListener('stage-unavailable',fallback);updatePlayLabel();
startScene();
motionPreference.addEventListener('change',event=>{if(event.matches)playing=false;syncScene();updatePlayLabel();});
$('#scene-play').addEventListener('click',()=>{playing=!playing;syncScene();updatePlayLabel();});
$('#energy').addEventListener('input',event=>{const value=Number(event.target.value);$('#energy-value').textContent=`${value}%`;scene?.setEnergy(value/100);$('.hero-preview').style.setProperty('--preview-duration',`${18-value*.1}s`);$('.hero-preview').style.setProperty('--preview-intensity',String(.35+value*.007));});
document.querySelectorAll('[data-mode]').forEach(button=>button.addEventListener('click',()=>{document.querySelectorAll('[data-mode]').forEach(b=>{b.classList.toggle('active',b===button);b.setAttribute('aria-pressed',String(b===button));});hero.dataset.mode=button.dataset.mode;scene?.setMode(button.dataset.mode);}));
$('#scene-replay').addEventListener('click',()=>{playing=true;syncScene();scene?.replay();$('.hero-preview').getAnimations({subtree:true}).forEach(animation=>{animation.currentTime=0;});if(!scene)startScene();updatePlayLabel();});
document.addEventListener('visibilitychange',syncScene);
window.addEventListener('online',()=>{if(!scene)startScene();});
$('.paper-hero').addEventListener('pointermove',event=>{
  if(!playing||motionPreference.matches||event.pointerType==='touch')return;
  const bounds=event.currentTarget.getBoundingClientRect();
  event.currentTarget.style.setProperty('--pointer-x',`${((event.clientX-bounds.left)/bounds.width-.5)*10}px`);
  event.currentTarget.style.setProperty('--pointer-y',`${((event.clientY-bounds.top)/bounds.height-.5)*8}px`);
});
$('.paper-hero').addEventListener('pointerleave',event=>{event.currentTarget.style.setProperty('--pointer-x','0px');event.currentTarget.style.setProperty('--pointer-y','0px');});
function openDemo(item,button){
  gallery.stopPreview();
  currentDemo=item;demoTrigger=button;$('#demo-language').textContent=tr(`${item.language==='zh'?'Chinese':'English'} · ${item.pages} interactive slides`,`${item.language==='zh'?'中文':'英文'} · ${item.pages} 页交互演示`);$('#demo-title').textContent=language==='zh'?item.titleZh:item.title;$('#demo-category').textContent=categoryName(item.category);$('#demo-frame').title=`${item.titleZh} / ${item.title}`;
  $('.demo-loading').hidden=false;$('#demo-dialog').showModal();document.body.style.overflow='hidden';syncScene();$('#demo-frame').src=assetUrl(item.url);$('#close-demo').focus();$('#standalone-demo').href=assetUrl(item.url);
}
$('#demo-frame').addEventListener('load',()=>{$('.demo-loading').hidden=true;});
$('#close-demo').addEventListener('click',()=>$('#demo-dialog').close());
$('#demo-dialog').addEventListener('close',()=>{$('#demo-frame').removeAttribute('src');$('#demo-dialog').classList.remove('is-expanded');updateFullscreenButton();document.body.style.overflow='';currentDemo=null;if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});syncScene();demoTrigger?.focus({preventScroll:true});});
function updateFullscreenButton(){
  $('#fullscreen-demo').setAttribute('aria-pressed',String(Boolean(document.fullscreenElement)||$('#demo-dialog').classList.contains('is-expanded')));
}
$('#fullscreen-demo').addEventListener('click',async()=>{
  if(document.fullscreenElement){await document.exitFullscreen().catch(()=>{});}
  else if($('#demo-dialog').classList.contains('is-expanded')){$('#demo-dialog').classList.remove('is-expanded');}
  else {
    try {
      if(!$('#demo-player').requestFullscreen)throw new Error('Use window expansion');
      await $('#demo-player').requestFullscreen();
    } catch { $('#demo-dialog').classList.add('is-expanded'); }
  }
  updateFullscreenButton();
});
document.addEventListener('fullscreenchange',updateFullscreenButton);
const figures={motivation:{image:'paper/teaser.webp',caption:'teaser-caption',en:'The appearance–behavior gap',zh:'外观与行为之间的差距'},method:{image:'paper/main-figure.webp',caption:'method-caption',en:'LiveDeck method overview',zh:'LiveDeck 方法总览'}};
document.querySelectorAll('[data-figure]').forEach(button=>button.addEventListener('click',()=>{currentFigure=figures[button.dataset.figure];figureTrigger=button;$('#figure-image').src=assetUrl(currentFigure.image);$('#figure-image').alt=$(`#${currentFigure.caption}`).textContent;$('#figure-title').textContent=currentFigure[language];$('#figure-viewport').classList.remove('zoomed');$('#figure-zoom').textContent=tr('Zoom in','放大');$('#figure-dialog').showModal();document.body.style.overflow='hidden';syncScene();$('#close-figure').focus();}));
$('#figure-zoom').addEventListener('click',()=>{const zoomed=$('#figure-viewport').classList.toggle('zoomed');$('#figure-zoom').textContent=zoomed?tr('Fit to screen','适应屏幕'):tr('Zoom in','放大');});
$('#close-figure').addEventListener('click',()=>$('#figure-dialog').close());
$('#figure-dialog').addEventListener('close',()=>{document.body.style.overflow='';currentFigure=null;syncScene();figureTrigger?.focus({preventScroll:true});});
for(const selector of ['#demo-dialog','#figure-dialog'])$(selector).addEventListener('click',event=>{if(event.target===$(selector)){const r=event.target.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)event.target.close();}});
$('#language').addEventListener('click',()=>{
  language=language==='en'?'zh':'en';document.documentElement.lang=language==='zh'?'zh-CN':'en';
  document.querySelectorAll('[data-i18n]').forEach(el=>el.innerHTML=language==='zh'?(chinese[el.dataset.i18n]||english.get(el.dataset.i18n)):english.get(el.dataset.i18n));
  $('#language').textContent=language==='zh'?'EN':'中文';$('#language').setAttribute('aria-label',language==='zh'?'Switch to English':'Switch to Chinese');
  renderResearch();renderGallery();renderResources();updatePlayLabel();
  for(const [selector,en,zh] of [['#energy','Scene energy','场景能量'],['#close-demo','Close showcase','关闭演示'],['#close-figure','Close figure','关闭图片'],['#fullscreen-demo','Toggle fullscreen','切换全屏'],['#standalone-demo','Open presentation in a new tab','在新标签页打开演示'],['.deck-languages','Presentation language','演示语言'],['.site-header nav','Main navigation','主导航'],['[data-figure="method"]','Enlarge the LiveDeck method figure','放大 LiveDeck 方法主图'],['[data-figure="motivation"]','Enlarge the appearance–behavior gap figure','放大外观与行为差距图'],['.scene-modes','Choose a live world','选择交互场景'],['#hero-canvas','A kinetic 3D canvas transforms code into flowing surfaces and spatial presentations','将代码转化为流动曲面与空间演示的 3D 画布'],['#author-list','Paper authors','论文作者'],['#hero-resources','Project resources','项目资源']])$(selector).setAttribute('aria-label',tr(en,zh));
  $('.skip-link').textContent=tr('Skip to the research','跳转到研究内容');
  document.querySelectorAll('.figure-open').forEach(button=>{button.querySelector('img').alt=tr(figures[button.dataset.figure].en,figures[button.dataset.figure].zh);});
});
let toastTimer;
function showToast(message){$('#toast').textContent=message;$('#toast').classList.add('visible');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').classList.remove('visible'),2500);}
$('#copy-citation').addEventListener('click',async()=>{try{await navigator.clipboard.writeText(site.citation);showToast(tr('Citation copied.','已复制引用。'));}catch{showToast(tr('Select the citation text to copy.','请选中引用文本进行复制。'));}});
const navObserver=new IntersectionObserver(entries=>{for(const entry of entries)if(entry.isIntersecting){document.querySelectorAll('.site-header nav a').forEach(link=>link.classList.toggle('current',link.hash===`#${entry.target.id}`));}},{rootMargin:'-15% 0px -65% 0px'});
['motivation','abstract','method','showcase'].forEach(id=>navObserver.observe(document.getElementById(id)));
const heroObserver=new IntersectionObserver(([entry])=>{heroVisible=entry.isIntersecting;syncScene();if(entry.intersectionRatio>=.5)document.querySelectorAll('.site-header nav a.current').forEach(link=>link.classList.remove('current'));},{threshold:[0,.5]});
heroObserver.observe($('.paper-hero'));
renderResearch();renderResources();
try{
  const response=await fetch(assetUrl('data/showcases.json'));
  if(!response.ok)throw new Error('Could not load showcases');
  const data=await response.json();items=data.items;renderGallery();
}catch(error){$('#showcase-grid').append(element('p','empty-state',tr('Showcases could not load. Please refresh the page.','案例未能加载，请刷新页面。')));console.error(error);}
