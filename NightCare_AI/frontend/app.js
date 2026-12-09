import {LocalMap} from "./map.js?v=7";
import {deviationThreshold,prepareTrace,trackTrace} from "./walk-navigation.js?v=2";

const $ = id => document.getElementById(id);
const escape = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fail = {
  drive_unsupported:"자동차 경로는 준비 중입니다. 직선거리만 표시합니다.",
  outside_region:"출발점 주변에 이 서비스에서 사용할 수 있는 보행도로가 없어요.",
  origin_off_network:"출발점 주변 75m 안에 연결할 수 있는 보행로가 없어요.",
  origin_on_steps:"출발점 근처에서 계단 없는 연결을 찾지 못했어요. 출발점을 일반 보행로로 옮겨 주세요.",
  facility_off_network:"시설에서 75m 이내의 보행망을 찾지 못했습니다.",
  coordinate_review:"시설 좌표를 검토 중이에요. 주소를 확인해 주세요.",
  disconnected:"이 서비스의 보행도로 데이터에서 출발점과 시설을 잇는 길을 찾지 못했어요.",
  profile_access_unconfirmed:"선택한 경로 조건으로 출발점이나 시설 입구의 도로 연결을 확인하지 못했습니다."
};
const kinds = {night:"공공심야약국",pharmacy:"일반약국",store:"안전상비의약품 판매점",other:"기타 야간 운영 약국"};
const officialStoreList="https://www.seongnam.go.kr/health/ht-pm030101?searchCategory=%EC%95%88%EC%A0%84%EC%83%81%EB%B9%84%EC%95%BD&searchGu=%EC%88%98%EC%A0%95%EA%B5%AC";
const storeDataSource="https://www.data.go.kr/data/15045034/fileData.do";
const originApproachNote = "가까운 일반 보행로에서 출발해요. 점선 연결에 계단이 있는지는 현장에서 확인해 주세요.";
const displayTime = value => value ? new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",year:"numeric",month:"short",day:"numeric",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date(value)) : "미계산";
const shortTime = value => new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",hour:"2-digit",minute:"2-digit",hourCycle:"h23"}).format(new Date(value));
const datetimeValue = () => new Date(Date.now()+9*3600000).toISOString().slice(0,16);
const defaults = () => ({purpose:"",patient:"",age:"",symptoms:[],other:"",knowsMedicine:false,medicine:"",purchaser:"",buyerRelation:"",traveler:"",urgent:null,mode:"",route_profile:"fastest",walk:"",speed:NaN,facility_preference:"any",when:"now",date:"",buffer:10});
let config, geography, facilities=[], lookup=new Map();
let actualOrigin, demo, wizard=defaults(), step="patient", editing=null, wizardResult, chatState={}, requestSequence;
let searchMode=null;
let aiIntake=false, guidedChatState;
let searchGeneration=0;
const suggestedWizardSpeed=()=>wizard.patient==="본인"&&wizard.traveler==="본인"&&wizard.age==="65세 이상 고령자"?.7:1.2;
const wizardSpeed=()=>wizard.walk?wizard.speed:suggestedWizardSpeed();
const chatSpeed=()=>chatState.speed??(chatState.walk==="slow"?.7:1.2);
let liveMap, homeMap, widgetMap, resultSelection, selected, mapFocus, activeRoute, plotLayer="", grids, chatBusy=false, searchBusy=false;
let openPharmacies, openOnly=false, homeOpenVersion=0;
const filters = new Set(["night","pharmacy","store","other"]);
const originMaps=new WeakMap();
const resultMaps=new WeakMap();
const chatMobile=matchMedia("(max-width: 540px)");
const facilityMark=type=>`<i class="facility-mark ${type}" aria-hidden="true"></i>`;
const menu=$("menu-toggle");
const menuDialog=$("mobile-menu");
const primaryNav=$("primary-nav");
function setMenu(open) {
  if (open===menuDialog.open) return;
  if (open) {
    menuDialog.append(primaryNav);
    menuDialog.showModal();
  } else {
    menuDialog.close();
    menu.after(primaryNav);
    menu.focus({preventScroll:true});
  }
  menu.setAttribute("aria-expanded",String(open));
}
menu.onclick=()=>setMenu(true);
$("close-mobile-menu").onclick=()=>setMenu(false);
primaryNav.addEventListener("click",event=>{
  if (event.target.closest("a, [data-widget]")) setMenu(false);
});
menuDialog.addEventListener("cancel",event=>{
  event.preventDefault();
  setMenu(false);
});
menuDialog.addEventListener("click",event=>{
  if (event.target!==menuDialog) return;
  const {left,right,top,bottom}=menuDialog.getBoundingClientRect();
  if (event.clientX<left||event.clientX>right||event.clientY<top||event.clientY>bottom) setMenu(false);
});
matchMedia("(max-width: 820px)").addEventListener("change",event=>{
  if (!event.matches) setMenu(false);
});

async function api(path,data,signal) {
  let response, body;
  try {
    response=await fetch("/api/"+path,data===undefined?{signal}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data),signal});
    body=await response.json();
  } catch {
    throw new Error("서버에 연결할 수 없어요. 잠시 후 다시 시도해 주세요.");
  }
  if (!response.ok) throw new Error(body.error||"서버 응답을 확인할 수 없습니다.");
  return body;
}

const button = (label, attributes="", type="quiet") => `<button type="button" class="button ${type}" ${attributes}>${label}</button>`;
const origin = () => demo?.origin || actualOrigin;
const originLabel = () => origin()?.label || "출발 위치 미선택";
const urgentHTML = () => `<aside class="emergency-strip emergency-result" role="alert">
  <div><span class="emergency-number" aria-hidden="true">119</span><strong>응급상황이 의심되면 즉시 119에 연락하세요.</strong><p><a href="https://www.e-gen.or.kr/egen/main.do" target="_blank" rel="noopener">응급의료포털에서 응급실 찾기</a></p></div>
  <a class="button danger" href="tel:119">119 전화</a></aside>`;

function syncOrigin() {
  if (chatResult && (chatResult.conditions.origin!==origin() || chatResult.demo!==Boolean(demo)
      || chatResult.conditions.departure!==(chatState.departure||demo?.departure))) clearChatResults();
  renderChatConditions();
  $("demo-indicator").textContent=demo?" · 켜짐":"";
  if (liveMap) {
    activeRoute=null;
    liveMap.route=null;
    liveMap.origin=origin();
    liveMap.draw();
  }
  if (openPharmacies) renderOpenPharmacies();
  const locationStatus=$("wizard-origin-status");
  if (locationStatus) {
    locationStatus.textContent=(demo?"시연 위치 · ":origin()?"출발 위치 · ":"")+originLabel();
    locationStatus.classList.toggle("has-origin",Boolean(origin()));
    const pickerMap=originMaps.get($("wizard-origin-picker"));
    if (pickerMap) {pickerMap.origin=origin();pickerMap.draw();}
    if (origin()) $("wizard-error").textContent="";
    syncWizardNext();
  }
}

function routePage() {
  const current=location.hash.slice(1);
  const aliases={"start-ai":"search-method",start:"search-method","ai-intake":"guided","ai-review":"guided","nearby":"night-info"};
  const id=aliases[current]||(["home","search-method","guided","chat","map","research","medicines","night-info"].includes(current)?current:"home");
  aiIntake=["ai-intake","ai-review"].includes(current);
  if (["guided","chat"].includes(id)&&searchMode!==id) {
    if (searchMode==="guided") shareWizard();
    if (searchMode==="chat"&&JSON.stringify(chatState)!==guidedChatState) shareChat();
    searchMode=id;
  }
  if (aiIntake) {wizardResult=null;step=wizardKeys().find(key=>key!=="summary"&&wizardIssue(key))||"summary";}
  const sectionId=id==="home"?"home-page":id;
  setMenu(false);
  if (id!=="chat"&&$("chat-conditions-dialog").open) $("chat-conditions-dialog").close();
  if (id!=="chat") finishChatLocation?.("현재 위치 요청을 닫았어요.");
  document.querySelectorAll(".page").forEach(node=>{node.hidden=node.id!==sectionId;});
  document.body.classList.toggle("chat-page-active",id==="chat");
  document.body.classList.toggle("home-page-active",id==="home");
  $("primary-nav").querySelectorAll("a").forEach(node=>{
    if (node.hash==="#"+id&&!aiIntake||node.hash==="#chat"&&aiIntake
        ||node.hash==="#guided"&&id==="search-method") node.setAttribute("aria-current","page");
    else node.removeAttribute("aria-current");
  });
  if (id==="guided") renderWizard();
  if (id==="chat") {renderChatConditions();scrollChat();}
  currentPage=id;
  if (id==="map") renderMap();
  $("main").scrollTop=0;
  window.scrollTo(0,0);
  if (id==="night-info") renderHomeMap();
  if (current==="nearby") $("nearby").scrollIntoView();
  if (id==="search-method") $(id).querySelector("h1").focus({preventScroll:true});
}

function modal(title,html) {
  widgetMap?.observer.disconnect();
  widgetMap=null;
  disposeOriginMap($("dialog-origin-picker"));
  $("dialog-title").textContent=title;
  $("dialog-content").innerHTML=html;
  if (!$("dialog").open) $("dialog").showModal();
}

function setOrigin(point,label,forDemo=false) {
  if (forDemo) {
    const date=$("demo-time").value;
    if (!date) { $("widget-error").textContent="시연 출발 날짜와 시간을 선택해 주세요."; return; }
    demo={origin:{...point,label},departure:date};
  } else {
    actualOrigin={...point,label};
    demo=null;
  }
  chatNeedsOrigin=false;
  chatOriginPrompt?.remove();
  clearChatAddressChoices();
  finishChatLocation?.("출발 위치를 다른 방법으로 설정했어요.");
  $("dialog").close();
  syncOrigin();
}

function locationWidget(forDemo=false,initialTab,onSelected) {
  if (!config) {modal("출발 위치","<p>지도 자료를 불러오는 중입니다. 잠시 후 다시 열어 주세요.</p>");return;}
  if (!forDemo) {
    modal("출발 위치 선택",'<div id="dialog-origin-picker"></div>');
    mountOriginPicker($("dialog-origin-picker"),"",initialTab,onSelected);
    return;
  }
  modal("시연 모드",`
      <p class="notice">선택한 출발 위치와 시간을 두 검색 방식에 적용합니다. 시설은 실제 데이터에서 불러옵니다.</p>
      <label for="demo-time">시연 출발 시각 · 한국 표준시</label><input type="datetime-local" id="demo-time" value="${demo?.departure||datetimeValue()}">
      <div class="chips">${["14:00","22:00","23:00","01:00"].map(t=>button(t,`data-demo-time="${t}"`)).join("")}</div>
      <div class="chips">${Object.keys(config.demo).map(name=>button(name,`data-demo-location="${name}"`)).join("")}</div>
      ${demo?button("시연 모드 끄기",'id="demo-off"'):""}
    <p id="widget-error" role="status" class="warning-text"></p>
    <label class="field" for="picker-map">지도에서 출발 위치를 눌러 주세요</label><canvas id="picker-map" tabindex="0" aria-label="출발 위치 지도. 방향키로 이동한 뒤 Enter로 선택할 수 있습니다."></canvas>
    <div class="chips">${button("확대",'id="picker-plus"')}${button("축소",'id="picker-minus"')}</div>`);
  const canvas=$("picker-map");
  widgetMap=new LocalMap(canvas,geography,{onPoint:async(x,y)=>{
    try {
      const point=await api("map/point",{x,y});
      if (canvas.isConnected && $("dialog").open) setOrigin(point,"지도에서 선택한 위치",true);
    } catch (error) {if (canvas.isConnected) $("widget-error").textContent=error.message;}
  }});
  $("picker-plus").onclick=()=>widgetMap.zoom(1.35);
  $("picker-minus").onclick=()=>widgetMap.zoom(.74);
  $("dialog-content").querySelectorAll("[data-demo-location]").forEach(node=>{
    node.onclick=()=>setOrigin(config.demo[node.dataset.demoLocation],node.dataset.demoLocation+" 대표 출발점",true);
  });
  $("dialog-content").querySelectorAll("[data-demo-time]").forEach(node=>{
    node.onclick=()=>{$("demo-time").value=($("demo-time").value||datetimeValue()).slice(0,10)+"T"+node.dataset.demoTime;};
  });
  if ($("demo-off")) $("demo-off").onclick=()=>{demo=null;$("dialog").close();syncOrigin();};
}

function disposeOriginMap(root) {
  if (!root) return;
  originMaps.get(root)?.observer.disconnect();
  originMaps.delete(root);
}

const canUseGPS=()=>window.isSecureContext&&Boolean(navigator.geolocation);
const gpsUnavailable=()=>!window.isSecureContext
  ?"이 주소에서는 현재 위치를 사용할 수 없어요. 주소 검색이나 지도 선택을 이용해 주세요."
  :"이 브라우저에서는 주소 검색이나 지도 선택을 이용해 주세요.";
const gpsError=error=>error.code===1
  ?"위치 권한을 허용하지 않았어요. 브라우저 설정에서 허용하거나 주소·지도에서 선택해 주세요."
  :"현재 위치를 확인하지 못했어요. 다시 시도하거나 주소·지도에서 선택해 주세요.";
const gpsAccuracyNote="위치 오차가 커서 경로가 안 나올 수 있어요. 지도에서 건물 입구나 가까운 보행로를 선택해 보세요.";

async function currentPosition(isActive) {
  const {coords}=await new Promise((resolve,reject)=>navigator.geolocation.getCurrentPosition(resolve,reject,
    {enableHighAccuracy:true,timeout:15000,maximumAge:12000}));
  if (!isActive()) return null;
  let point={lat:coords.latitude,lon:coords.longitude};
  try {point=await api("map/point",point);} catch {}
  if (!isActive()) return null;
  const accuracy=Math.round(coords.accuracy);
  return {point,accuracy,label:accuracy>30?`현재 위치 · 오차 약 ${accuracy}m`:"현재 위치"};
}

function mountOriginPicker(root,initialQuery="",initialTab=initialQuery?1:0,onSelected) {
  const prefix=root.id;
  const tabs=[["gps","현재 위치"],["address","주소 검색"],["map","지도 선택"]];
  root.innerHTML=`<div class="origin-tabs" role="tablist" aria-label="출발 위치 지정 방법">${tabs.map(([key,label])=>
    `<button type="button" role="tab" id="${prefix}-${key}" data-origin-tab="${key}" aria-controls="${prefix}-panel">${label}</button>`).join("")}</div>
    <div class="origin-panel" id="${prefix}-panel" role="tabpanel"></div>`;
  const controls=[...root.querySelectorAll("[data-origin-tab]")];
  const panel=root.querySelector(".origin-panel");
  const dialog=root.closest("dialog");
  const stillActive=element=>element.isConnected && !root.closest("[hidden]") && (!dialog||dialog.open);
  let query=initialQuery;
  let addressKind="address";
  const chooseOrigin=(point,label)=>{setOrigin(point,label);onSelected?.();};

  function selectTab(index,focus=false) {
    disposeOriginMap(root);
    controls.forEach((control,i)=>{
      control.setAttribute("aria-selected",i===index);
      control.tabIndex=i===index?0:-1;
    });
    const active=controls[index];
    panel.setAttribute("aria-labelledby",active.id);
    if (focus) active.focus();
    const method=active.dataset.originTab;
    if (method==="gps") {
      const available=canUseGPS();
      const message=available?"브라우저가 위치 권한을 요청합니다. 정확한 위치를 허용하면 출발점을 설정할 수 있어요.":
        gpsUnavailable();
      panel.innerHTML=`<div class="origin-gps"><strong>현재 위치를 출발점으로 사용</strong><p class="muted">${message}</p>
        ${button("현재 위치 가져오기",`data-gps ${available?"":"disabled"}`,"primary")}<p role="status" class="warning-text"></p></div>`;
      const control=panel.querySelector("[data-gps]");
      const status=panel.querySelector("[role=status]");
      control.onclick=async()=>{
        if (!available) return;
        control.disabled=true;
        status.textContent="브라우저 위치 권한을 확인하고 있어요.";
        try {
          const position=await currentPosition(()=>stillActive(control));
          if (!position) return;
          chooseOrigin(position.point,position.label);
          status.textContent=position.accuracy>75?gpsAccuracyNote:"";
        } catch(error) {
          if (stillActive(control)) status.textContent=gpsError(error);
        } finally {
          control.disabled=false;
        }
      };
    } else if (method==="address") {
      const isAddress=addressKind==="address";
      const label=isAddress?"도로명주소 또는 장소명":"등록 시설 이름 또는 주소";
      const hint=isAddress?"주소나 장소명을 카카오에 보내 출발 위치를 확인해요. 주소는 시·구와 건물번호를 함께 입력하면 더 정확해요.":
        "NightCare에 등록된 약국과 편의점을 찾을 수 있어요.";
      const toggle=`<button class="button quiet" type="button" data-address-kind>${isAddress?"등록 시설로 검색":"주소·장소로 검색"}</button>`;
      panel.innerHTML=`<form><label for="${prefix}-query">${label}</label><div class="origin-search"><input id="${prefix}-query" value="${escape(query)}" placeholder="${isAddress?"예: 가천대역, 성남대로 1342":"예: 청년약국"}" required minlength="2" maxlength="120" aria-describedby="${prefix}-query-hint"><button class="button primary" type="submit">검색</button></div><p id="${prefix}-query-hint" class="muted">${hint}</p></form><div class="origin-results" aria-live="polite"></div>${toggle}`;
      const form=panel.querySelector("form");
      const input=form.querySelector("input");
      const submit=form.querySelector("button");
      const list=panel.querySelector(".origin-results");
      const choose=(result,label=result.label)=>{
        list.textContent="출발 위치를 설정했어요.";
        chooseOrigin(result,label);
      };
      const switchKind=panel.querySelector("[data-address-kind]");
      if (switchKind) switchKind.onclick=()=>{
        addressKind=isAddress?"facility":"address";
        selectTab(index);
        panel.querySelector("input").focus();
      };
      input.oninput=()=>{query=input.value;list.replaceChildren();};
      form.onsubmit=async event=>{
        event.preventDefault();
        if (submit.disabled) return;
        const requested=input.value.trim().replace(/\s+/g," ");
        submit.disabled=true;
        input.readOnly=true;
        list.textContent="출발 위치를 찾고 있어요.";
        try {
          const parsed=isAddress?addressInChat(requested):null;
          let kind=parsed?.landmark?"landmark":addressKind;
          let results=await api("geocode",{query:requested,kind});
          if (!stillActive(form)) return;
          if (kind==="address"&&!parsed?.building&&!results.length) {
            kind="landmark";
            results=await api("geocode",{query:requested,kind});
          }
          if (!stillActive(form)) return;
          if (kind==="address") {
            const hasBuildingNumber=/\s\d+(?:-\d+)?$/.test(requested);
            const hasRegion=/(?:시|군|구)\s/.test(requested);
            const address=requested.replace(/^경기도 /,"경기 ");
            const exact=results.filter(result=>hasBuildingNumber && (result.label===address ||
              (hasRegion && result.label.endsWith(` ${address}`))));
            if (exact.length===1) {choose(exact[0]);return;}
          }
          list.replaceChildren();
          if (!results.length) list.textContent=isAddress?
            "일치하는 주소나 장소를 찾지 못했어요. 검색어를 확인하거나 지도에서 지정해 주세요.":
            "일치하는 등록 시설이 없어요. 시설 이름을 확인하거나 지도에서 위치를 지정해 주세요.";
          else if (isAddress) list.textContent="출발할 위치를 선택해 주세요.";
          results.forEach(result=>{
            const choice=document.createElement("button");
            choice.type="button";choice.className="map-result";
            choice.textContent=isAddress?[result.label,result.name].filter(Boolean).join(" · "):`${result.name} · ${result.label}`;
            choice.onclick=()=>choose(result,kind==="landmark"&&result.name?`${result.name} · ${result.label}`:result.label);
            list.append(choice);
          });
        } catch(error) {if (stillActive(form)) list.textContent=error.message;}
        finally {submit.disabled=false;input.readOnly=false;}
      };
    } else {
      panel.innerHTML=`<p class="muted">지도에서 출발점을 선택해 주세요.</p><div class="canvas-wrap"><canvas class="origin-map" tabindex="0" aria-label="출발 위치 지도. 방향키로 이동하고 Enter로 선택할 수 있습니다."></canvas><div class="zoom"><button type="button" aria-label="출발 지도 확대">+</button><button type="button" aria-label="출발 지도 축소">−</button></div></div><p role="status" class="warning-text"></p>`;
      const canvas=panel.querySelector("canvas");
      if (!geography) {panel.querySelector("[role=status]").textContent="지도 자료를 불러오는 중이에요.";return;}
      const map=new LocalMap(canvas,geography,{onPoint:async(x,y)=>{
        try {
          const point=await api("map/point",{x,y});
          if (stillActive(canvas)) {chooseOrigin(point,"지도에서 선택한 위치");map.origin=point;map.draw();}
        } catch(error) {if (stillActive(canvas)) panel.querySelector("[role=status]").textContent=error.message;}
      }});
      map.origin=origin();
      if (Number.isFinite(map.origin?.x)&&Number.isFinite(map.origin?.y)) map.focus(map.origin);
      else map.draw();
      originMaps.set(root,map);
      const [plus,minus]=panel.querySelectorAll("button");
      plus.onclick=()=>map.zoom(1.35);
      minus.onclick=()=>map.zoom(.74);
    }
  }

  controls.forEach((control,index)=>{
    control.onclick=()=>selectTab(index);
    control.onkeydown=event=>{
      const targets={ArrowLeft:(index+controls.length-1)%controls.length,ArrowRight:(index+1)%controls.length,Home:0,End:controls.length-1};
      if (!(event.key in targets)) return;
      event.preventDefault();
      selectTab(targets[event.key],true);
    };
  });
  selectTab(initialTab);
}

const patientOptions=[
  ["본인","person","제가 사용할 약을 찾고 있어요."],
  ["가족 또는 지인","people","가까운 분을 위해 찾고 있어요."],
  ["기타","heart","다른 상황으로 약을 찾고 있어요."],
];
const ageOptions=[
  ["영유아","person","약을 사기 전에 약사에게 확인해 주세요."],
  ["어린이","people","복용하실 분이 6~12세예요."],
  ["청소년","people","복용하실 분이 13~18세예요."],
  ["성인","person","성인이 복용할 약을 찾고 있어요."],
  ["65세 이상 고령자","walk","실제 방문자의 보행 조건은 다음 단계에서 정해요."],
];
const symptomOptions=[
  ["두통","pill"],["발열 및 통증","temperature"],["감기 증상","heart"],["소화불량","wave"],
  ["근육통 및 관절통","walk"],["known","pill"],["기타 증상","more"],
];
const quickPurposes={pharmacy:"운영시간에 맞는 약국",prescription:"처방전 조제",symptoms:"증상으로 찾기",medicine:"약 이름으로 찾기",store:"안전상비의약품 판매점"};
const travelOptions=[["walk","walk","걸어서 이동할 예정이에요.","도보"],["drive","car","시설 위치와 참고용 직선거리를 안내해요.","자동차"]];
const routeProfiles={
  fastest:{label:"가장 빠른 길",icon:"clock",hint:"같은 보행속도를 기준으로 가장 짧은 경로를 찾아요.",color:"#096257"},
  no_stairs:{label:"계단 회피",icon:"walk",hint:"지도에 계단으로 기록된 구간을 피하는 짧은 길을 찾아요.",color:"#816029"},
  comfortable:{label:"편한 길",icon:"heart",hint:"기록된 계단을 피하고 보도를 우선해요. 지형 자료가 있는 곳은 경사도 고려해요.",color:"#24677d"},
};
const walkingOptions=[
  ["adult","walk","연구 기준 · 1.2m/s","일반 보행"],
  ["slow","clock","연구 기준 · 0.7m/s","느린 보행"],
  ["custom","list","방문자의 보행속도를 입력해 주세요.","속도 직접 입력"],
];
const timeOptions=[["now","지금 출발"],["30","30분 후"],["60","1시간 후"],["date","시간 직접 설정"]];
const wizardSteps=[
  ["patient","이용 대상","누구를 위해 약국을 찾고 계신가요?"],
  ["purpose","이용 목적","어떤 도움이 필요하세요?"],
  ["age","연령대","약을 복용하실 분의 연령대를 알려주세요."],
  ["medicine","증상·의약품","어떤 이유로 약이 필요하신가요?"],
  ["location","출발 위치","어디에서 출발하시나요?"],
  ["mode","이동수단","어떤 방법으로 이동하실 건가요?"],
  ["summary","출발 시각·확인","언제 출발하실 예정인가요?"],
];
const activeWizardSteps=()=>wizardSteps.filter(([key])=>
  (key!=="medicine"||!["pharmacy","prescription"].includes(wizard.purpose))
  && (key!=="age"||wizard.purpose!=="pharmacy"));
const wizardKeys=()=>activeWizardSteps().map(([key])=>key);
const hasOther=()=>wizard.symptoms.includes("기타 증상");
const selectedMedicine=()=>["medicine","store"].includes(wizard.purpose)||wizard.purpose==="symptoms"&&wizard.knowsMedicine?wizard.medicine.trim():"";
const selectedSymptoms=()=>wizard.purpose==="symptoms"
  ? [...wizard.symptoms.filter(value=>value!=="기타 증상"),...(hasOther()&&wizard.other.trim()?[wizard.other.trim()]:[])] : [];
const symptomPressed=value=>wizard.purpose==="symptoms"&&(value==="known"?wizard.knowsMedicine:wizard.symptoms.includes(value));
const needsScreening=()=>wizard.purpose==="symptoms"&&wizard.symptoms.length>0;
const isTylenolBrand=value=>String(value??"").replace(/\s+/g,"")==="타이레놀";

function syncProductChoices() {
  const panel=$("product-choices");
  if (!panel) return;
  panel.hidden=!isTylenolBrand(wizard.medicine);
  if (panel.hidden) return;
  const products=(config?.store_products||[]).filter(name=>name.includes("타이레놀"));
  panel.innerHTML='<p>이미 찾으시는 제품이 있으면 포장에 적힌 이름을 골라주세요.</p>'+
    '<div class="chips">'+products.map(name=>button(escape(name),'data-product-choice="'+escape(name)+'"')).join("")+'</div>';
}

function optionContent(label,icon,hint="") {
  return `<span class="option-icon" aria-hidden="true"><i class="choice-icon choice-icon-${icon}"></i></span>
    <span class="option-text"><strong>${escape(label)}</strong>${hint?`<small>${escape(hint)}</small>`:""}</span><span class="option-indicator" aria-hidden="true"></span>`;
}
function choices(key,options,pair=false) {
  return `<div class="option-grid ${pair?"option-grid-pair":""}">${options.map(([value,icon,hint,label=value])=>
    `<button type="button" class="option" data-choice="${key}" data-value="${escape(value)}" aria-label="${escape(label)}" aria-pressed="${wizard[key]===value}">${optionContent(label,icon,hint)}</button>`).join("")}</div>`;
}
function choiceChips(key,options) {
  return `<div class="chips">${options.map(([value,label])=>
    `<button type="button" class="chip" data-choice="${key}" data-value="${value}" aria-pressed="${wizard[key]===value}">${label}</button>`).join("")}</div>`;
}
function buyerSettings() {
  return `<details class="wizard-advanced buyer-details" ${wizard.buyerRelation||wizard.purchaser?"open":""}><summary>편의점에서 구매할 분 (선택)</summary>
    <p class="muted">약을 드실 분과 구매할 분이 다를 수 있어요.</p>
    ${choiceChips("buyerRelation",[["본인","제가 구매해요"],["다른 사람","다른 분이 구매해요"]])}
    ${wizard.buyerRelation?
      choiceChips("purchaser",[["yes","12세 이상이며 초등학생 아님"],["no","12세 미만 또는 초등학생"],["unknown","아직 모르겠어요"]]):""}</details>`;
}
function symptomPicker() {
  if (wizard.purpose!=="symptoms") {
    return `<div class="field"><label for="medicine-input">필요한 약의 종류 또는 제품명 (선택)</label><input id="medicine-input" data-input="medicine" value="${escape(wizard.medicine)}" placeholder="예: 두통약, 소화제" maxlength="120" list="store-products"><datalist id="store-products">${(config?.store_products||[]).map(value=>`<option value="${escape(value)}"></option>`).join("")}</datalist></div>
      <div class="chips">${(config?.intent_categories||[]).map(name=>button(escape(name),`data-product-choice="${escape(name)}"`)).join("")}</div>
      <div id="product-choices" class="notice" hidden></div>
      ${button("공식 의약품 정보 검색",'data-widget="medicine-lookup"')}
      ${buyerSettings()}`;
  }
  return `<div class="symptom-intro"><p class="muted">해당하는 증상을 골라주세요. 여러 개 선택할 수 있어요.</p><span id="symptom-count" role="status"></span></div>
  <div class="option-grid option-grid-pair symptom-grid" role="group" aria-label="증상과 필요한 약 선택">
  ${symptomOptions.map(([value,icon])=>{
    const label=value==="known"?"필요한 약을 알고 있어요":value;
    const field=value==="known"?"medicine-field":value==="기타 증상"?"other-symptom-field":"";
    return `<button type="button" class="option" data-symptom="${value}" aria-pressed="${symptomPressed(value)}" ${field?`aria-controls="${field}"`:""}>${optionContent(label,icon)}</button>`;
  }).join("")}</div>
  <div id="medicine-field" class="field revealed-field"><label for="medicine-input">의약품 이름 또는 종류</label><input id="medicine-input" data-input="medicine" value="${escape(wizard.medicine)}" placeholder="예: 해열진통제" maxlength="120">${button("공식 의약품 정보 검색",'data-widget="medicine-lookup"')}</div>
  <div id="other-symptom-field" class="field revealed-field"><label for="symptoms-text">기타 증상</label><textarea id="symptoms-text" data-input="other" rows="2" maxlength="300" placeholder="예: 배가 아파요.">${escape(wizard.other)}</textarea></div>
  <fieldset id="symptom-safety" class="wizard-safety"><legend>응급 증상 확인</legend>
    <p class="muted">심한 호흡곤란, 의식 저하, 심한 흉통·출혈, 약물 과다복용 의심 또는 심한 알레르기 반응이 있나요?</p>
    ${choiceChips("urgent",[[true,"있어요 · 119 안내"],[false,"해당 없어요"]])}
    <div id="symptom-emergency">${urgentHTML()}</div>
  </fieldset>
  <p class="notice selection-note">선택하신 증상은 약을 구할 곳을 찾는 데 사용돼요.</p>${buyerSettings()}`;
}
function syncSymptoms() {
  $("medicine-field").hidden=!symptomPressed("known");
  $("other-symptom-field").hidden=!symptomPressed("기타 증상");
  $("symptom-safety").hidden=!needsScreening();
  $("symptom-emergency").hidden=wizard.urgent!==true;
  const count=wizard.purpose==="symptoms"?wizard.symptoms.length+Number(wizard.knowsMedicine):0;
  $("symptom-count").textContent=count?`${count}개 선택`:"";
  $("wizard").querySelectorAll("[data-symptom]").forEach(node=>node.setAttribute("aria-pressed",symptomPressed(node.dataset.symptom)));
  $("wizard").querySelectorAll('[data-choice="urgent"]').forEach(node=>{
    node.setAttribute("aria-pressed",String(wizard[node.dataset.choice])===node.dataset.value);
  });
  syncWizardNext();
}
function routeSettings() {
  const profiles=wizard.mode==="drive"?'<p class="notice">자동차 이동은 시설 위치와 직선거리로 안내해요.</p>':
    `${choices("route_profile",Object.entries(routeProfiles).map(([key,profile])=>[key,profile.icon,profile.hint,profile.label]))}
    <p class="notice selection-note">도로 기록과 지형 자료를 바탕으로 안내해요. 현장과 다를 수 있어요.</p>`;
  const types=wizard.purpose==="store"?["store"]:["pharmacy","night","other",...(["symptoms","medicine"].includes(wizard.purpose)?["store"]:[])];
  return `${profiles}<div class="wizard-subsection"><strong>선호하는 시설 유형</strong>
    ${choiceChips("facility_preference",[["any","상관없어요"],...types.map(type=>[type,kinds[type]])])}</div>`;
}
function walkerSettings() {
  return `<p class="muted">복용하실 분과 방문하실 분이 다를 수 있어요. 방문하실 분을 기준으로 골라주세요.</p>
    ${choiceChips("traveler",[["본인","제가 직접 가요"],["다른 사람","다른 분이 가요"],["미정","아직 모르겠어요"]])}
    <p class="muted">제안 보행속도 ${suggestedWizardSpeed()}m/s</p>
    ${choices("walk",[["","walk","방문자 기준 제안값을 사용해요.","제안 속도 사용"],...walkingOptions])}<div id="walk-speed-field" class="field" ${wizard.walk==="custom"?"":"hidden"}>
    <label for="speed">보행속도 (m/s)</label><input id="speed" data-input="speed" type="number" min="0.3" max="2.5" step="0.1" value="${Number.isFinite(wizard.speed)?wizard.speed:""}"></div>`;
}
function reviewSettings() {
  const need=[...selectedSymptoms(),selectedMedicine()].filter(Boolean).join(" · ");
  const rows=[
    ["purpose","이용 목적",quickPurposes[wizard.purpose]],["patient","이용 대상",wizard.patient],
    ...(wizardKeys().includes("age")?[["age","복용자 연령대",wizard.age]]:[]),
    ...(wizardKeys().includes("medicine")?[["medicine","증상·의약품",need||"미입력"]]:[]),
    ["location","출발 위치",originLabel()],["mode","이동 방법",wizard.mode==="drive"?"자동차":"도보"],
    ...(wizard.mode==="walk"?[["mode","방문자 보행속도",[wizard.traveler,wizardSpeed()+"m/s"].filter(Boolean).join(" · ")]]:[]),
    ["mode","경로 설정",`${wizard.mode==="drive"?"시설 위치와 직선거리":routeProfiles[wizard.route_profile].label} · ${kinds[wizard.facility_preference]||"시설 유형 상관없음"}`],
  ].map(([key,label,value])=>`<div class="summary-row"><strong>${label}</strong><span>${escape(value||"미입력")}</span>${button("수정",`data-edit="${key}" aria-label="${label} 수정"`)}</div>`).join("");
  const time=demo?`<p class="notice">시연 출발 시각 · ${escape(displayTime(demo.departure+"+09:00"))}</p>`:
    `${choiceChips("when",timeOptions)}<div id="depart-field" ${wizard.when==="date"?"":"hidden"}><label for="depart-input">희망 출발 시각</label><input id="depart-input" data-input="date" type="datetime-local" value="${escape(wizard.date)}"></div>`;
  return `<div class="wizard-subsection"><strong>출발 시각 · 한국 시간</strong>${time}</div>
  <details class="wizard-advanced" open><summary>선택한 검색 조건</summary><div class="wizard-review">${rows}</div></details>
  <details class="wizard-advanced"><summary>운영 종료 여유 설정</summary><div class="field"><label for="buffer">권장 여유시간 (분)</label><input id="buffer" data-input="buffer" type="number" min="0" max="60" value="${Number.isFinite(wizard.buffer)?wizard.buffer:""}"></div></details>`;
}

function renderWizard(focus=false,originTab) {
  const animate=$("wizard").querySelector(".wizard-panel")?.dataset.step!==step;
  disposeOriginMap($("wizard-origin-picker"));
  disposeResultMap($("wizard"));
  if (wizardResult) {
    $("wizard").innerHTML=renderResults(wizardResult,true);
    mountResultMap($("wizard"),wizardResult,resultSelection);
    if (focus) $("wizard").querySelector("h1")?.focus();
    return;
  }
  const stages=activeWizardSteps(), index=stages.findIndex(([key])=>key===step);
  if (index<0) {step="purpose";renderWizard(focus,originTab);return;}
  const [,label,title]=stages[index];
  const percent=Math.round((index+1)/stages.length*100);
  const renderBody={
    purpose:()=>choices("purpose",Object.entries(quickPurposes).map(([key,label])=>
      [key,({pharmacy:"clock",prescription:"list",symptoms:"cross",store:"bag"})[key]||"pill","",label])),
    patient:()=>choices("patient",patientOptions),
    age:()=>choices("age",ageOptions,true)+choiceChips("age",[["잘 모르겠어요","연령대를 잘 모르겠어요"]]),
    medicine:symptomPicker,
    location:()=>`<div id="wizard-origin-picker"></div><div class="origin-footer"><p id="wizard-origin-status" class="origin-status ${origin()?"has-origin":""}" role="status">${demo?"시연 위치 · ":origin()?"출발 위치 · ":""}${escape(originLabel())}</p>${button("시연 출발점 선택",'data-widget="demo"')}</div>`,
    mode:()=>choices("mode",travelOptions,true)+(wizard.mode?`<details class="wizard-advanced movement-details" ${editing||wizard.walk||wizard.traveler||wizard.route_profile!=="fastest"?"open":""}><summary>보행속도·경로·시설 선호 설정</summary>${wizard.mode==="walk"?walkerSettings():""}${routeSettings()}</details>`:""),
    summary:reviewSettings,
  };
  const stepsList=stages.map(([key,name],i)=>{
    const item=`<span>${i<index?"✓":i+1}</span>${name}`;
    return `<li ${i===index?'aria-current="step"':""} ${i<index?'class="completed"':""}>${i<index?`<button type="button" data-goto="${key}">${item}</button>`:`<div>${item}</div>`}</li>`;
  }).join("");
  const hint={patient:"선택한 내용은 이전 단계에서 바꿀 수 있어요.",location:"현재 위치, 시설 주소, 지도 중 편한 방법으로 출발지를 지정하세요.",summary:"출발 예정 시간과 약국의 지정 운영시간을 함께 비교해요."}[step];
  $("wizard").innerHTML=`<div class="wizard-layout">
    <aside class="wizard-steps" aria-label="맞춤 검색 단계"><p class="wizard-rail-title">맞춤 검색 단계</p>
      <ol>${stepsList}</ol>${aiIntake?"":'<a class="text-link" href="#chat">이 조건으로 대화하기</a>'}</aside>
    <div class="panel wizard-panel" data-step="${step}">
      <div class="progress"><div class="wizard-progress-meta"><span>단계 <strong>${String(index+1).padStart(2,"0")}</strong> <span class="wizard-total">/ ${String(stages.length).padStart(2,"0")}</span></span><span class="wizard-percent">${percent}% 진행</span></div>
      <progress class="visually-hidden" aria-label="검색 진행 상태" value="${index+1}" max="${stages.length}"></progress>
      <div class="progress-segments" aria-hidden="true">${stages.map((_,i)=>`<span class="${i<=index?"reached":""}"></span>`).join("")}</div></div>
      <div class="wizard-content ${animate?"wizard-enter":""}"><p class="wizard-step-label">${label}</p><h1 class="wizard-question" tabindex="-1">${title}</h1>${hint?`<p class="wizard-question-hint">${hint}</p>`:""}${renderBody[step]()}</div>
      <p id="wizard-error" role="alert" class="warning-text"></p>
      <div class="wizard-actions">${index||editing?button(editing?"수정 취소":"이전 단계",'data-prev',"wizard-back"):`<a class="button wizard-back" href="#home">홈으로</a>`}${button(step==="summary"?(aiIntake?"이 조건으로 대화 시작":"조건에 맞는 시설 찾기"):editing?"확인으로 돌아가기":"다음 단계",'data-next',"primary")}</div></div></div>`;
  if ($("wizard-origin-picker")) mountOriginPicker($("wizard-origin-picker"),"",originTab);
  if ($("symptom-count")) syncSymptoms();
  syncProductChoices();
  syncWizardNext();
  if (focus) {
    $("wizard").querySelector(".wizard-question").focus({preventScroll:true});
    $("wizard").querySelector(".wizard-panel").scrollIntoView({block:"start",behavior:"instant"});
  }
}

function wizardIssue(key) {
  if (["purpose","patient","age","mode"].includes(key)&&!wizard[key]) return "항목을 선택해 주세요.";
  if (key==="location"&&!origin()) return "출발 위치를 먼저 선택해 주세요.";
  if (key==="medicine") {
    if (!wizard.purpose) return "필요한 도움을 선택해 주세요.";
    if (wizard.purpose!=="symptoms") return "";
    if (wizard.knowsMedicine&&!selectedMedicine()) return "의약품 이름이나 종류를 입력해 주세요.";
    if (hasOther()&&!wizard.other.trim()) return "기타 증상을 입력해 주세요.";
    if (!selectedSymptoms().length&&!selectedMedicine()) return "해당하는 항목을 하나 이상 선택해 주세요.";
    if (needsScreening()&&wizard.urgent!==false) return "응급 증상 여부를 확인해 주세요.";
  }
  if (key==="mode"&&wizard.mode==="walk"&&!(wizardSpeed()>=.3&&wizardSpeed()<=2.5)) return "보행속도는 0.3~2.5m/s 범위로 입력해 주세요.";
  if (key==="summary") {
    if (!demo&&wizard.when==="date"&&!wizard.date) return "출발 날짜와 시간을 입력해 주세요.";
    if (!(wizard.buffer>=0&&wizard.buffer<=60)) return "권장 여유시간은 0~60분 범위로 입력해 주세요.";
    const missing=wizardKeys().slice(0,-1).find(key=>wizardIssue(key));
    if (missing) return "검색 조건을 다시 확인해 주세요.";
  }
  return "";
}
function syncWizardNext() {
  const next=$("wizard").querySelector("[data-next]");
  if (next) next.disabled=Boolean(wizardIssue(step))||searchBusy;
}
function departure() {
  if (demo) return demo.departure;
  if (wizard.when==="date") return wizard.date;
  if (wizard.when==="now") return undefined;
  return new Date(Date.now()+Number(wizard.when)*60000).toISOString();
}
async function next() {
  if (searchBusy) return;
  const error=$("wizard-error");
  const issue=wizardIssue(step);
  if (issue) {error.textContent=issue;return;}
  if (step!=="summary") {
    const keys=wizardKeys();
    step=editing?"summary":keys[keys.indexOf(step)+1];
    editing=null;renderWizard(true);return;
  }
  if (aiIntake) {
    shareWizard();
    session.searchMode="chat";
    location.hash="chat";
    bubble("선택한 조건을 적용했어요. 필요한 내용을 더 알려주시거나 구매처를 찾아보세요.");
    const actions=document.createElement("div");
    actions.className="row-actions chat-intake-actions";
    actions.innerHTML=`${button("구매처 찾기",'data-chat-run',"primary")}<a class="button quiet" href="#ai-review">조건 수정</a>`;
    $("chat-log").append(actions);
    renderChatConditions();
    return;
  }
  searchBusy=true;
  const control=$("wizard").querySelector("[data-next]");
  control.disabled=true;control.textContent="시설 확인 중…";
  const generation=searchGeneration;
  const conditions={...wizardConditions(),origin:origin(),available_only:true};
  try {
    const result=await api("recommendations",conditions);
    if (generation!==searchGeneration) return;
    wizardResult={...result,conditions,demo:Boolean(demo),age:wizard.age,need:quickPurposes[wizard.purpose]};
    resultSelection=null;
    renderWizard(true);
  } catch (problem) {
    error.textContent=problem.message;
    control.textContent="조건에 맞는 시설 찾기";
  } finally {searchBusy=false;syncWizardNext();}
}


const statusText={scheduled:"예상 도착이 자료상 운영시간에 해당",near:"예상 도착 후 운영 종료 임박",
  open_now:"현재 운영시간 내 · 자동차 도착 시각 미계산",
  conflict:"운영시간 자료 불일치 · 전화 확인 필요",unknown:"예상 도착 시 운영 여부 미확인",
  registration:"24시간 운영 등록 기준 · 실제 영업 및 재고 미확인",outside:"예상 도착이 자료상 운영시간 밖"};
const recommendationReason={scheduled:"도보로 도착할 때 운영시간에 해당하는 시설이에요.",near:"도보 경로가 있고 도착 후 운영 종료가 가까워요.",
  conflict:"경로를 계산했어요. 운영시간은 약국에 확인해 주세요.",unknown:"도보 경로가 확인된 주변 시설이에요.",
  registration:"지정 품목 구매 조건에 맞는 등록 판매점이에요.",outside:"도보 경로를 확인할 수 있어요. 출발 시각을 바꿔보세요."};
const networkLabels={coordinate_review:"좌표 검토 필요 · 도보 경로 제외",outside_snap_limit:"시설 주변 도로망 75m 연결 범위 밖",
  not_reached_from_test_origins:"대표 출발지에서 연결 경로 미확인",reachable_from_test_origin:"대표 출발지에서 연결 확인 · 사용자 위치별 재계산"};
function externalDirections(facility, {origin:departure,mode}={}) {
  if (facility.coordinate_review) return "";
  const hasDeparture=Number.isFinite(departure?.lat)&&Number.isFinite(departure?.lon);
  const destination=`${encodeURIComponent(facility.name)},${facility.lat},${facility.lon}`;
  let path=`to/${destination}`;
  if (hasDeparture) {
    const start=`${encodeURIComponent("출발지")},${departure.lat.toFixed(6)},${departure.lon.toFixed(6)}`;
    const kakaoMode={walk:"walk",drive:"car"}[mode];
    path=kakaoMode?`by/${kakaoMode}/${start}/${destination}`:`from/${start}/to/${destination}`;
  }
  const url=`https://map.kakao.com/link/${path}`;
  return `<a class="button quiet" href="${url}" target="_blank" rel="noopener noreferrer">카카오맵 길찾기</a>${
    hasDeparture?'<small class="map-credit">링크를 열면 출발지와 목적지 좌표를 카카오맵에 전달해요.</small>':""}`;
}

function facilityCard(facility,item) {
  const tel=facility.phone?.replace(/[^0-9+]/g,"");
  const isSenior=item && (item.conditions?.walk==="slow"||item.conditions?.speed===.7);
  const metrics=item?.route?`<dl class="route-metrics"><div><dt>도보 시간</dt><dd>${item.minutes}분</dd></div><div><dt>보행 거리</dt><dd>${item.route.distance.toLocaleString()}m</dd></div><div><dt>도착 예정</dt><dd>${shortTime(item.arrival)}</dd></div></dl>${isSenior?`<p class="route-label">연구 기준 · ${item.minutes<=12?"접근 양호":item.minutes<=24?"접근 주의":"접근 취약"}</p>`:""}`:
    item?`<p class="muted">직선거리 ${item.straight.toLocaleString()}m · ${fail[item.failure]||"경로 미계산"}</p>`:"";
  const status=item?.route||["registration","open_now"].includes(item?.status)?statusText[item.status]:"도착 시각 미계산";
  return `<article class="facility" ${item?`data-facility-card="${facility.id}"`:""}><span class="tag">${facilityMark(facility.type)}${facility.registration_pending?"판매 등록 확인 중":kinds[facility.type]}</span><h3>${escape(facility.name)}</h3>
    ${item?`<p class="${["near","outside","conflict"].includes(item.status)?"warning-text":""}"><strong>${status}</strong>${item.holiday?" · 공휴일":""}</p>
    ${item.closes?`<p class="muted">${item.status==="conflict"?"자료상 종료":"운영 종료"} ${displayTime(item.closes)} · 도착 후 약 ${Math.max(0,Math.floor(item.margin))}분</p>`:""}`:""}
    ${metrics}${item?.purchase_class?`<p class="route-label">${purchaseLabels[item.purchase_class]}</p>`:""}${item?.route&&facility.type!=="store"?`<p class="route-label">${item.preferred?"선호 시설 유형 · ":""}${recommendationReason[item.status]}</p>`:""}
    <p>${escape(facility.address)}</p>${tel?`<p class="muted">${escape(facility.phone)}</p>`:""}
    ${facility.coordinate_review?'<p class="warning-text">좌표 검토 필요</p>':""}
    <p class="muted">${facility.registration_pending?"변경된 상호의 판매 등록을 확인 중이에요.":facility.type==="store"?"24시간 운영 등록 기준 · 실제 영업 및 재고 미확인":"실제 영업 및 재고 미확인"}</p>
    <div class="row-actions">${item?button(item.route?"이동경로 보기":"위치 보기",`data-result-facility="${facility.id}"`):""}
    ${item&&!item.route?externalDirections(facility,item.conditions):""}
    ${button("상세정보",`data-details="${facility.id}"`)}
    ${tel?`<a class="button quiet" href="tel:${tel}">전화하기</a>`:""}</div></article>`;
}

const purchaseLabels={A:"공식 지정 제품 확인",B:"관련 지정 품목의 구매 후보",C:"약사 상담·구매 여부 확인"};
const storeRestriction={buyer:"편의점에서는 12세 미만이거나 초등학교에 재학 중인 분에게 안전상비의약품을 판매할 수 없어요. 다른 분이 대신 구매한다면 구매자 조건을 바꿔 주세요.",
  consultation:"복용하실 분의 상황을 약사나 의료진에게 먼저 알려주세요.",quantity:"등록 판매점은 지정 의약품별 1회 한 포장을 판매할 수 있어요."};
function storeNotice(result) {
  return `지정된 ${result.related_medicine_category}를 취급할 수 있는 등록 편의점이에요. 실제 영업과 재고는 방문 전에 확인해 주세요.${result.buyer_verified?"":" 구매자 조건은 아직 확인되지 않았어요."}`;
}

const operatingPharmacy=item=>["scheduled","near","open_now"].includes(item.status);
function renderResults(result,guided=false) {
  if (result.urgent) return urgentHTML()+(guided?button("검색 조건 수정",'data-goto="medicine"'):"");
  if (result.safety_question) return `<p class="notice" role="alert">${escape(result.safety_question)}</p>`+
    (guided?button("증상 다시 확인",'data-goto="medicine"'):"");
  const candidate=result.items.filter(operatingPharmacy).slice(0,6);
  const stores=result.items.filter(r=>r.status==="registration").slice(0,result.store_only?6:3);
  const first=[...candidate,...stores].find(r=>r.route)||candidate[0]||stores[0];
  const card=item=>{
    const html=facilityCard(item.facility,{...item,conditions:result.conditions});
    return item===first?`<div class="priority-facility"><p class="priority-label">우선 확인할 시설</p>${html}</div>`:html;
  };
  const heading=guided?"h1":"h2";
  const titleId=guided?"result-map-title":"chat-result-map-title";
  return `<div class="results guided-results"><${heading} class="results-title" tabindex="-1">시설 검색 결과</${heading}><div class="notice result-summary">
    ${result.demo?"<strong>시연 모드 · </strong>":""}출발 ${displayTime(result.departure)} · 현재 ${displayTime(result.now)}<br>
    ${escape(result.conditions?.origin?.label||"선택한 출발 위치")} · ${result.conditions?.mode==="drive"?"자동차":`도보 ${result.walking_speed??result.conditions?.speed??1.2}m/s`}
    ${result.conditions?.medicine?` · ${escape(result.conditions.medicine)}`:""}
    <div class="result-context">${[
      result.applied?.patientRelation&&`이용 대상 ${result.applied.patientRelation}`,
      (result.age||result.applied?.patientAgeGroup)&&`복용자 연령 ${result.age||result.applied.patientAgeGroup}`,
      result.applied?.travelerRelation&&`이동자 ${result.applied.travelerRelation}`,
      result.applied?.travelerAgeGroup,
      result.related_medicine_category||result.need
    ].filter(Boolean).map(value=>`<span>${escape(value)}</span>`).join("")}</div><div class="chips">${guided?button("검색 조건 수정",'data-goto="summary"'):button("대화 조건 확인",'data-chat-review')}</div></div>
    ${result.failure?`<div class="notice"><p>${fail[result.failure]} 보행 거리와 시간은 경로가 계산되면 표시돼요.</p>
      <div class="row-actions">${result.failure==="drive_unsupported"?button("도보로 다시 계산",'data-retry-walk',"primary"):
        button("지도에서 출발지 다시 지정",'data-repick-origin')}</div></div>`:""}
    ${result.conditions?.purpose==="prescription"?'<p class="notice">처방전 조제가 가능한지 방문 전에 약국에 확인해 주세요.</p>':""}
    ${result.store_restriction||result.store_conditions_unmet?`<p class="notice">${storeRestriction[result.store_restriction]||"현재 구매 목적에 맞는 공식 지정 분류를 확인하기 어려워 약국을 안내해요."}</p>`:""}
    ${!first&&!result.failure?`<div class="notice search-alternatives"><h2>조건에 맞는 구매처를 확인하지 못했어요.</h2>
      <div class="row-actions">${guided?button("검색 조건 다시 설정",'data-goto="summary"',"primary"):button("대화 조건 수정",'data-chat-review',"primary")}
      ${button("주소 직접 입력",'data-widget="location" data-location-tab="1"')}</div></div>`:""}
    <div class="guided-result-layout"><section class="guided-result-cards" aria-label="검색 결과 목록">
    ${candidate.length?`<h2>${result.conditions?.mode==="drive"?"현재 운영시간 내 약국":"도착 시간에 운영하는 약국"}</h2><p class="muted">자료에 기록된 운영시간 기준이에요. 방문 전에 전화로 확인해 주세요.</p><div class="result-list">${candidate.map(card).join("")}</div>`:result.store_only||result.failure||!stores.length?"":`<p class="notice">도착 시간에 운영을 확인한 약국이 없어요.</p>`}
    ${stores.length?`<h2>안전상비의약품 등록 판매점</h2><p class="muted">${escape(storeNotice(result))}</p><div class="result-list">${stores.map(card).join("")}</div>`:""}
    <div class="chips"><a class="button quiet" href="#map">주변 시설 지도</a><a class="button quiet" href="https://www.e-gen.or.kr/egen/main.do" target="_blank" rel="noopener">응급의료포털</a></div>
    </section><aside class="panel guided-result-map" aria-labelledby="${titleId}" data-first="${first?.facility.id||""}">
      <h2 id="${titleId}" tabindex="-1">시설 위치와 이동경로</h2>
      <div class="canvas-wrap"><canvas class="search-result-canvas" id="${guided?"wizard-result-map":"chat-result-map"}" tabindex="0" aria-label="검색 결과 지도. 방향키로 이동하고 더하기·빼기 키로 확대·축소할 수 있습니다."></canvas><div class="zoom"><button type="button" aria-label="결과 지도 확대">+</button><button type="button" aria-label="결과 지도 축소">−</button></div></div>
      <div class="search-result-map-status" id="${guided?"result-map-status":"chat-result-map-status"}" role="status"></div>
      <p class="map-credit">지도 자료 © OpenStreetMap contributors · 캡스톤 보행망</p>
    </aside></div></div>`;
}

function disposeResultMap(root) {
  resultMaps.get(root)?.map.observer.disconnect();
  resultMaps.delete(root);
}

function mountResultMap(root,result,selectedId) {
  const canvas=root.querySelector(".search-result-canvas");
  if (!canvas||!geography) return;
  const aside=canvas.closest("aside");
  const map=new LocalMap(canvas,geography,{onFacility:facility=>selectResultFacility(root,facility.id)});
  resultMaps.set(root,{map,result});
  map.origin=result.conditions.origin;
  const ids=new Set([...root.querySelectorAll("[data-facility-card]")].map(node=>node.dataset.facilityCard));
  map.facilities=result.items.filter(item=>ids.has(item.facility.id)).map(item=>item.facility);
  const [plus,minus]=aside.querySelectorAll(".zoom button");
  plus.onclick=()=>map.zoom(1.35);
  minus.onclick=()=>map.zoom(.74);
  if (aside.dataset.first) selectResultFacility(root,selectedId||aside.dataset.first);
  else aside.querySelector(".search-result-map-status").textContent="표시할 시설이 없습니다.";
}

function selectResultFacility(root,id,scroll=false) {
  const entry=resultMaps.get(root);
  const item=entry?.result.items.find(r=>r.facility.id===id);
  if (!item) return;
  if (root.id==="wizard") resultSelection=id;
  root.querySelectorAll("[data-facility-card]").forEach(card=>{
    card.classList.toggle("facility-selected",card.dataset.facilityCard===id);
  });
  showSelectedRoute(root,entry,item,entry.result.route_profile||"fastest");
  if (scroll) root.querySelector(".guided-result-map h2").focus();
}

function elevationSummary(route) {
  if (!route.dem_covered_m) return route.dem_uncovered_m?"지형 자료에서 경사를 확인하지 못했어요.":"";
  const meters=value=>value>0&&value<1?"1m 미만":`${Math.round(value).toLocaleString()}m`;
  const missing=route.dem_uncovered_m?` · 경사 미확인 ${meters(route.dem_uncovered_m)}`:"";
  return `지형 추정 · 누적 상승 ${meters(route.dem_ascent_m)} · 하강 ${meters(route.dem_descent_m)}${missing}`;
}

function showSelectedRoute(root,entry,item,profile) {
  const {facility,route}=item;
  const {x,y}=entry.result.conditions.origin;
  const destination=[facility.x,facility.y];
  const departure=Number.isFinite(x)&&Number.isFinite(y)?[x,y]:null;
  const points=[destination];
  if (departure) points.push(departure);
  if (route) points.push(...route.points,...route.connectors.flat());
  entry.map.selectedId=facility.id;
  entry.map.route=route?.points;
  entry.map.routeColor=routeProfiles[profile].color;
  entry.map.routeConnectors=route?.connectors||[];
  entry.map.fitRoute(points);
  const annotations=route?[
    elevationSummary(route),
    route.origin_approach_unverified?originApproachNote:"",
    route.tagged_steps_m?`계단 표기 ${route.tagged_steps_m}m`:"",
    route.tagged_incline_m?`경사 표기 ${route.tagged_incline_m}m`:"",
    route.tagged_rough_m?`비포장·거친 노면 표기 ${route.tagged_rough_m}m`:"",
  ].filter(Boolean):[];
  root.querySelector(".search-result-map-status").innerHTML=`<strong>${escape(facility.name)}</strong>
    ${route?`<p>${routeProfiles[profile].label} · 도보 ${item.minutes}분 · ${route.distance.toLocaleString()}m</p>
      <p class="map-credit">도착 예정 ${shortTime(item.arrival)} · ${statusText[item.status]}${annotations.length?`<br>${annotations.join(" · ")}`:""}${entry.map.routeConnectors.length?"<br>점선은 출발점·시설에서 도로망까지의 추정 연결입니다.":""}</p>`
    :`<p>${fail[item.failure]||"이 시설의 실제 이동 경로는 미산정입니다."}</p>`}
    <div class="row-actions">${route?button("도보 안내 미리보기",'data-walk-preview',"primary"):""}${externalDirections(facility,entry.result.conditions)}
      ${!route&&entry.result.conditions.mode==="walk"&&!["coordinate_review","facility_off_network"].includes(item.failure)?button("출발지 다시 지정",'data-repick-origin'):""}</div>`;
  root.querySelector("[data-walk-preview]")?.addEventListener("click",()=>walkPreview(item,{...entry.result.conditions,departure:entry.result.departure},entry.result.demo));
}

function showDetails(facility) {
  if (!facility) return;
  const tel=facility.phone?.replace(/[^0-9+]/g,"");
  const minuteText=value=>`${value>=1440?"다음 날 ":""}${String(Math.floor(value/60)%24).padStart(2,"0")}:${String(value%60).padStart(2,"0")}`;
  const weekdayLabels={mon:"월요일",tue:"화요일",wed:"수요일",thu:"목요일",fri:"금요일",sat:"토요일",sun:"일요일",holiday:"공휴일"};
  const schedule=Object.entries(facility.opening_schedule||{}).map(([key,m])=>[weekdayLabels[key],
    m.open_min!=null&&m.close_min!=null?`${minuteText(m.open_min)}–${minuteText(m.close_min)}`:"미확인"]);
  const type=facility.registration_pending?"판매 등록 확인 중":kinds[facility.type];
  const entries=[["시설 유형",type],["주소",facility.address],["전화번호",facility.phone||"미확인"],
    ["좌표",`${facility.lat.toFixed(6)}, ${facility.lon.toFixed(6)} · ${facility.coordinate_review?"검토 필요":facility.type==="store"?"등록 좌표 · 현장 미확인":"좌표 검토 통과"}`],
    ["보행망",networkLabels[facility.network_status]||"미확인"],
    ...(facility.type==="store"?[["판매 등록",facility.registration||"미확인"],["현재 영업","미확인"]]:
      [["2026 공공심야 지정",facility.public_night?`${facility.night_from} ~ ${facility.night_to}`:"해당 없음"],
       ...(facility.hours?[["공공심야 지정 운영시간",`${facility.hours[0]}–다음 날 ${facility.hours[1]}`]]:[]),
       ["운영시간 대조",facility.schedule_conflict?"API 시간표와 공식 공공심야 지정 시간 불일치":"기록된 불일치 없음"],...schedule]),
    ["의약품 재고","미확인"],["자료 출처·기준일",`${facility.source||"출처 미확인"} · ${facility.reference||"기준일 미확인"}`]];
  modal(facility.name,`<p class="detail-type ${facility.type}">${facilityMark(facility.type)}${escape(type)}</p>
    ${facility.registration_pending?'<div class="notice store-notice"><strong>변경된 상호의 판매 등록을 확인 중이에요.</strong><p>구매 가능 여부는 방문 전 확인해 주세요.</p></div>':
      facility.type==="store"?'<div class="notice store-notice"><strong>영업 여부 및 재고 미확인</strong><p>지도 핀은 등록 주소의 건물 위치예요. 층과 호수는 상세 주소를 확인해 주세요.</p></div>':""}
    <dl class="condition-list">${entries.map(([label,value])=>`<div><dt>${label}</dt><dd>${escape(value)}</dd></div>`).join("")}</dl>
    ${facility.night_source?`<p><a href="${escape(facility.night_source)}" target="_blank" rel="noopener noreferrer">공공심야약국 공식 지정 자료</a></p>`:""}
    <div class="row-actions modal-actions">${tel?`<a class="button primary" href="tel:${tel}">전화하기</a>`:""}
    ${button("지도에서 위치 보기",`data-map-focus="${escape(facility.id)}"`)}
    ${facility.type==="store"?`<a class="button quiet" href="https://map.kakao.com/link/search/${encodeURIComponent(facility.address)}" target="_blank" rel="noopener noreferrer">카카오맵에서 주소 검색</a>`:""}
    ${facility.type!=="store"&&!facility.coordinate_review?button("도보 경로 보기",'id="detail-walk"'):""}</div>`);
  if ($("detail-walk")) $("detail-walk").onclick=()=>{
    if (!origin()) locationWidget(false,0,()=>findFacilityWalk(facility));
    else findFacilityWalk(facility);
  };
}

async function findFacilityWalk(facility) {
  modal("도보 경로","<p role='status'>보행도로망에서 경로를 확인하고 있어요.</p>");
  const content=$("dialog-content").firstElementChild;
  const conditions={origin:origin(),mode:"walk",speed:1.2,departure:demo?.departure,route_profile:"fastest"};
  try {
    const {items}=await api("routes",{...conditions,id:facility.id});
    if (!content.isConnected || !$("dialog").open) return;
    const item=items[0];
    if (!item?.route) {
      content.textContent=fail[item?.failure]||"이 시설까지의 보행 경로를 확인하지 못했어요.";
      return;
    }
    $("dialog").close();
    walkPreview(item,conditions,Boolean(demo));
  } catch(error) {
    if (content.isConnected) content.textContent=error.message;
  }
}

let closeWalk=()=>{};
$("walk-dialog").addEventListener("close",event=>{if (!event.currentTarget.open) closeWalk();});
function walkPreview(item,conditions,isDemo) {
  closeWalk();
  const dialog=$("walk-dialog"), content=$("walk-content"), title=$("walk-title");
  const facility=item.facility, speed=conditions.speed||(item.route.distance&&item.minutes?item.route.distance/(item.minutes*60):1.2);
  let selectedRoute=item, activeProfile=item.route.profile||conditions.route_profile||"fastest", live=false, follow=true;
  const tel=facility.phone?.replace(/[^0-9+]/g,"");
  dialog.classList.remove("is-navigating");
  title.textContent="경로 미리보기";
  content.innerHTML=`<div id="walk-instruction" class="walk-instruction" role="status" hidden></div>
    <div class="walk-map-wrap"><canvas id="walk-map" tabindex="0" aria-label="도보 경로 지도. 방향키로 이동할 수 있습니다."></canvas>
      <div class="walk-map-controls"><button class="button quiet" type="button" id="walk-fit">전체 경로</button><button class="button quiet" type="button" id="walk-locate">현재 위치</button></div></div>
    <p class="map-credit">© OpenStreetMap contributors · 캡스톤 보행망</p>
    <div id="walk-options" class="walk-options" aria-label="도보 경로 비교" role="group"></div>
    <dl class="route-metrics" id="walk-metrics"></dl>
    <h3>${escape(facility.name)}</h3><p id="walk-operating" class="walk-operating"></p>
    <p class="muted">방문 전에 운영 여부와 재고를 확인해 주세요.</p>
    <p id="walk-status" class="notice" role="status">${isDemo?"실시간 안내는 실제 출발 위치로 검색한 뒤 시작할 수 있어요.":"안내 중 위치를 NightCare 서버에서 보행망과 대조해 남은 거리와 방향을 계산해요. 페이지를 열어 두세요."}</p>
    <div class="row-actions">
      ${tel?`<a class="button quiet" href="tel:${tel}">전화하기</a>`:""}
      <button type="button" class="button primary" id="walk-start" ${isDemo?"disabled":""}>길안내 시작</button>
      <button type="button" class="button quiet" id="walk-voice" aria-pressed="false" hidden>음성 켜기</button>
    </div>`;
  if (!dialog.open) dialog.showModal();
  const map=new LocalMap($("walk-map"),geography);
  const status=$("walk-status"), instruction=$("walk-instruction"), start=$("walk-start"), voice=$("walk-voice");
  const choices=$("walk-options");
  let path, progress=null, watching=null, wakeLock, lastUpdate=0, offRoute=0, lastReroute=0, recoveredUntil=0, busy=false, closed=false, spoken="", keepAwake=false, staleTimer;
  map.facilities=[facility];
  map.selectedId=facility.id;
  map.origin=conditions.origin;
  const candidates=new Map([[activeProfile,item]]);
  const routeRequest=(profile,changes={},signal)=>api("routes",{
    ...conditions,...changes,id:facility.id,route_profile:profile,available_only:false
  },signal);
  const signature=route=>JSON.stringify([route.points,route.connectors]);
  const fit=()=>map.fitRoute([...selectedRoute.route.trace,[facility.x,facility.y]],{top:32,right:32,bottom:64,left:32});
  $("walk-fit").onclick=()=>{follow=false;fit();};
  $("walk-locate").onclick=async()=>{
    if (live&&map.origin) {
      follow=true;map.followPosition(map.origin,map.heading);map.draw();return;
    }
    if (!canUseGPS()) {status.textContent=gpsUnavailable();return;}
    try {
      const fix=await currentPosition(()=>!closed);
      if (!fix||!Number.isFinite(fix.point.x)) {
        if (!closed) status.textContent="현재 위치를 지도에 표시하지 못했어요.";
        return;
      }
      map.origin=fix.point;map.followPosition(fix.point);map.draw();
    } catch(error) {
      if (!closed) status.textContent=gpsError(error);
    }
  };
  const drawRoute=route=>{
    path=prepareTrace(route.trace);
    progress=null;
    map.route=route.points;
    map.routeConnectors=route.connectors;
    map.routeColor=routeProfiles[activeProfile].color;
    if (live&&map.origin&&follow) {map.followPosition(map.origin,map.heading);map.draw();}
    else fit();
  };
  const metrics=(distance,seconds,arrival)=>{
    $("walk-metrics").innerHTML=`<div><dt>거리</dt><dd>${Math.round(distance).toLocaleString()}m</dd></div>
      <div><dt>예상 도보</dt><dd>${Math.ceil(seconds/60)}분</dd></div><div><dt>도착 예정</dt><dd>${shortTime(arrival)}</dd></div>`;
    $("walk-operating").textContent=selectedRoute.closes&&new Date(arrival)>=new Date(selectedRoute.closes)
      ?"예상 도착 시 운영 종료":statusText[selectedRoute.status]||"예상 도착 시 운영 여부 미확인";
  };
  const showAlternatives=option=>{
    map.alternativeRoutes=[...new Map([...candidates.values()].filter(value=>value?.route&&signature(value.route)!==signature(option.route))
      .map(value=>[signature(value.route),value.route.points])).values()];
  };
  const selectOption=(profile,option)=>{
    activeProfile=profile;selectedRoute=option;
    showAlternatives(option);
    drawRoute(option.route);
    metrics(option.route.distance,option.minutes*60,option.arrival);
  };
  const renderOptions=()=>{
    const focusedProfile=choices.contains(document.activeElement)?document.activeElement.dataset.routeProfile:null;
    const profileKeys=Object.keys(routeProfiles);
    const geometry=new Map([...candidates].filter(([,option])=>option?.route)
      .map(([profile,option])=>[profile,signature(option.route)]));
    choices.replaceChildren();
    for (const profile of profileKeys) {
      const option=candidates.get(profile);
      const control=document.createElement("button");
      control.type="button";control.className="walk-option";
      control.dataset.routeProfile=profile;
      control.setAttribute("aria-pressed",String(profile===activeProfile));
      control.disabled=!option?.route&&!option?.requestError;
      const {label,hint}=routeProfiles[profile];
      if (!option?.route) {
        const message=option?.requestError||(!candidates.has(profile)?"경로 계산 중이에요.":
          option?.failure==="disconnected"&&profile!=="fastest"?"계단을 피해서 목적지까지 이어지는 길을 보행망에서 찾지 못했어요.":
          fail[option?.failure]||"이 기준으로 경로를 찾지 못했어요.");
        control.innerHTML=`<strong>${label}</strong><small>${escape(message)}</small>`;
        if (option?.requestError) {
          control.insertAdjacentHTML("beforeend","<small>눌러서 다시 계산</small>");
          control.onclick=()=>loadOption(profile);
        }
        choices.append(control);
        continue;
      }
      const sameRoutes=profileKeys.filter(other=>other!==profile&&geometry.get(other)===geometry.get(profile))
        .map(other=>routeProfiles[other].label);
      const tags=[
        option.route.tagged_steps_m&&`계단 ${Math.round(option.route.tagged_steps_m)}m`,
        option.route.tagged_incline_m&&`경사 ${Math.round(option.route.tagged_incline_m)}m`,
        option.route.tagged_rough_m&&`거친 노면 ${Math.round(option.route.tagged_rough_m)}m`,
      ].filter(Boolean);
      const elevation=elevationSummary(option.route);
      control.innerHTML=`<strong>${label}</strong>
        <small>${Math.ceil(option.minutes)}분 · ${Math.round(option.route.distance).toLocaleString()}m · ${shortTime(option.arrival)} 도착</small>
        <small>${hint}</small>
        ${option.route.origin_approach_unverified?`<small>${originApproachNote}</small>`:""}
        ${elevation?`<small>${elevation}</small>`:""}
        ${sameRoutes.length?`<small>같은 경로 · ${sameRoutes.join(", ")}</small>`:""}
        ${tags.length?`<small>도로망에 기록된 구간 · ${tags.join(" · ")}</small>`:""}
        <small>${statusText[option.status]||"운영 여부 미확인"}</small>`;
      control.onclick=()=>{
        selectOption(profile,option);
        for (const row of choices.querySelectorAll("[data-route-profile]")) {
          row.setAttribute("aria-pressed",String(row.dataset.routeProfile===profile));
        }
      };
      choices.append(control);
    }
    if (focusedProfile) choices.querySelector(`[data-route-profile="${focusedProfile}"]`)?.focus({preventScroll:true});
  };
  async function loadOption(profile) {
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),30000);
    candidates.delete(profile);
    renderOptions();
    let option;
    try {
      const result=await routeRequest(profile,{},controller.signal);
      option=result.items[0]||{failure:result.failure};
    } catch (error) {
      option={requestError:controller.signal.aborted?"경로 계산 응답이 늦어지고 있어요.":error.message};
    } finally {
      clearTimeout(timeout);
    }
    if (closed||live) return;
    candidates.set(profile,option);
    showAlternatives(selectedRoute);
    map.draw();
    renderOptions();
  }
  selectOption(activeProfile,item);
  renderOptions();
  for (const profile of Object.keys(routeProfiles)) {
    if (profile!==activeProfile) loadOption(profile);
  }
  const requestWakeLock=async()=>{
    if (!keepAwake || wakeLock&&!wakeLock.released || document.hidden) return;
    const lock=await navigator.wakeLock?.request("screen").catch(()=>null);
    if (keepAwake) wakeLock=lock;
    else lock?.release().catch(()=>{});
  };
  const stop=()=>{
    if (watching!==null) navigator.geolocation.clearWatch(watching);
    watching=null;
    clearTimeout(staleTimer);
    keepAwake=false;
    wakeLock?.release().catch(()=>{});
    document.removeEventListener("visibilitychange",requestWakeLock);
    if (voice.getAttribute("aria-pressed")==="true") window.speechSynthesis?.cancel();
  };
  closeWalk=()=>{closed=true;stop();map.observer.disconnect();};
  const speak=text=>{
    if (spoken===text || voice.getAttribute("aria-pressed")!=="true") return;
    spoken=text;
    const utterance=new SpeechSynthesisUtterance(text);
    utterance.lang="ko-KR";
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utterance);
  };
  const showInstruction=(text,state="")=>{
    if (instruction.textContent!==text) instruction.textContent=text;
    instruction.dataset.state=state;
  };
  voice.onclick=()=>{
    const enabled=voice.getAttribute("aria-pressed")!=="true";
    voice.setAttribute("aria-pressed",String(enabled));
    voice.textContent=enabled?"음성 끄기":"음성 켜기";
    if (enabled) {spoken="";speak(instruction.textContent);}
    else window.speechSynthesis.cancel();
  };
  const onPosition=async({coords,timestamp})=>{
    if (closed || watching===null || document.hidden) return;
    if (Date.now()-timestamp>15000) return;
    clearTimeout(staleTimer);
    staleTimer=setTimeout(()=>{
      offRoute=0;
      showInstruction("GPS 신호를 기다리고 있어요","checking");
      status.textContent="위치 신호가 끊겼어요. GPS 신호가 돌아오면 안내를 이어가요.";
    },22000);
    if (coords.accuracy>45) {
      offRoute=0;
      showInstruction("GPS 오차가 커서 경로를 확인 중이에요","checking");
      status.textContent=`위치 오차가 약 ${Math.round(coords.accuracy)}m예요. GPS가 안정되면 경로 이탈을 다시 확인해요.`;
      return;
    }
    if (busy || Date.now()-lastUpdate<1600) return;
    lastUpdate=Date.now();
    busy=true;
    try {
      const point=await api("map/point",{lat:coords.latitude,lon:coords.longitude});
      if (closed || watching===null) return;
      map.origin=point;
      map.heading=coords.heading;
      if (follow) map.followPosition(point,coords.heading);
      map.draw();
      const tolerance=deviationThreshold(coords.accuracy);
      const fix=trackTrace(path,[point.x,point.y],progress,tolerance);
      if (fix.toDestination<=20 && coords.accuracy<=22 && (fix.remaining<=32 || path.total<30)) {
        stop();
        title.textContent="길안내 완료";
        showInstruction("목적지 주변에 도착했어요.");
        status.textContent="시설 이름과 출입구를 확인해 주세요.";
        start.textContent="닫기";
        start.onclick=()=>dialog.close();
        voice.hidden=true;
        return;
      }
      if (fix.offset>tolerance) {
        offRoute++;
        if (offRoute<2) {
          showInstruction("경로에서 벗어났는지 확인 중이에요","checking");
          status.textContent="다음 GPS 위치를 받아 경로 이탈 여부를 확인해요.";
          return;
        }
        speak("경로를 이탈했어요.");
        if (Date.now()-lastReroute<12000) {
          if (instruction.dataset.state!=="deviation") showInstruction("경로를 이탈했어요","deviation");
          return;
        }
        lastReroute=Date.now();
        showInstruction("경로 이탈 · 새 길을 찾는 중","deviation");
        status.textContent="현재 위치에서 경로를 다시 계산하고 있어요.";
        const {items}=await routeRequest(activeProfile,{origin:point,departure:null});
        if (closed || watching===null) return;
        if (!items[0]?.route) {
          showInstruction("경로 이탈 · 새 경로를 찾지 못했어요","deviation");
          status.textContent="현재 위치에서 다시 연결할 보행로를 찾지 못했어요. 가까운 보행로에서 위치를 확인해 주세요.";
          return;
        }
        const updated=items[0];
        selectedRoute=updated;
        drawRoute(updated.route);
        metrics(updated.route.distance,updated.route.distance/speed,updated.arrival);
        recoveredUntil=Date.now()+5000;
        showInstruction("경로를 벗어나 새 길로 안내해요","deviation");
        status.textContent=updated.route.origin_approach_unverified?originApproachNote:"현재 위치에서 새 경로로 안내해요.";
        offRoute=0;
        return;
      }
      offRoute=0;
      progress=fix.progress;
      const distance=fix.next?fix.next.at-progress:fix.remaining;
      const direction=fix.next?`앞에서 ${fix.next.text}`:"앞에 목적지가 있어요";
      if (Date.now()>=recoveredUntil) {
        showInstruction(`${Math.max(0,Math.round(distance/5)*5)}m ${direction}`);
        if (fix.next && distance<=50) speak(`약 50미터 이내에서 ${fix.next.text}`);
        else spoken="";
      }
      const seconds=fix.remaining/speed;
      metrics(fix.remaining,seconds,Date.now()+seconds*1000);
      status.textContent="보행도로망 기준 안내예요. 현장 표지와 횡단보도를 확인해 주세요.";
    } catch(error) {
      if (!closed && watching!==null) {
        if (offRoute>=2) showInstruction("경로 이탈 · 재탐색을 기다리는 중","deviation");
        status.textContent=error.message;
      }
    } finally {
      busy=false;
    }
  };
  start.onclick=()=>{
    if (!window.isSecureContext || !navigator.geolocation) {
      status.textContent="실시간 위치는 HTTPS 페이지에서 사용할 수 있어요.";
      return;
    }
    instruction.hidden=false;
    live=true;follow=true;choices.hidden=true;
    dialog.classList.add("is-navigating");
    map.alternativeRoutes=[];
    title.textContent="도보 길안내";
    showInstruction("현재 위치 확인 중","checking");
    status.textContent="브라우저에서 위치 사용을 허용해 주세요.";
    start.textContent="안내 종료";
    start.onclick=()=>dialog.close();
    voice.hidden=!("speechSynthesis" in window);
    watching=navigator.geolocation.watchPosition(onPosition,error=>{
      if (closed || watching===null) return;
      offRoute=0;
      showInstruction("현재 위치를 확인할 수 없어요","checking");
      status.textContent=error.code===1?"브라우저 설정에서 위치 권한을 허용한 뒤 안내를 다시 시작해 주세요.":"GPS 신호를 기다리고 있어요. 열린 공간에서 위치를 다시 확인해 주세요.";
      if (error.code===1) stop();
    },{enableHighAccuracy:true,maximumAge:2000,timeout:16000});
    keepAwake=true;
    document.addEventListener("visibilitychange",requestWakeLock);
    requestWakeLock();
  };
}

function renderHomeMap() {
  const night=facilities.filter(f=>f.type==="night");
  const schedules=new Set(night.flatMap(f=>f.hours?[f.hours.join("–")]:[]));
  $("night-hours").textContent=schedules.size===1?[...schedules][0]:night.length?"약국별 확인":"미확인";
  $("night-count").textContent=`${night.length}곳`;
  $("night-list").innerHTML=night.map(f=>`<button class="nearby-item" type="button" data-details="${escape(f.id)}">
    ${facilityMark(f.type)}
    <span><strong>${escape(f.name)}</strong><small>${escape(f.address.replace(/^경기도 성남시 수정구\s+/, ""))}</small></span>
    <span class="nearby-hours">${f.hours?escape(f.hours.join("–")):"미확인"}</span></button>`).join("") || '<p class="empty-state">등록된 공공심야약국 정보가 없어요.</p>';
  $("night-list").setAttribute("aria-busy","false");
  const [left,bottom,right,top]=geography.bounds;
  const bounds=[Math.min(left,...night.map(f=>f.x)),Math.min(bottom,...night.map(f=>f.y)),
    Math.max(right,...night.map(f=>f.x)),Math.max(top,...night.map(f=>f.y))];
  homeMap=new LocalMap($("home-map"),{...geography,bounds},{onFacility:showDetails});
  homeMap.facilities=night;
  homeMap.draw();
}

async function renderOpenPharmacies() {
  const version=++homeOpenVersion;
  const departure=actualOrigin;
  const list=$("home-open-list");
  const rows=[...openPharmacies].map(([id,status])=>({facility:lookup.get(id),status})).filter(item=>item.facility);
  if (!rows.length) {
    list.innerHTML='<p class="empty-state">현재 운영시간에 해당하는 약국을 확인하지 못했어요.</p>';
    return;
  }
  if (departure) rows.sort((a,b)=>Number(a.facility.coordinate_review)-Number(b.facility.coordinate_review)||
    Math.hypot(a.facility.x-departure.x,a.facility.y-departure.y)-Math.hypot(b.facility.x-departure.x,b.facility.y-departure.y));
  const [first]=rows;
  const show=metrics=>{
    list.innerHTML=`<button class="nearby-item" type="button" data-details="${escape(first.facility.id)}">
      ${facilityMark(first.facility.type)}<span><strong>${escape(first.facility.name)}</strong><small>${escape(metrics)}</small></span>
      <span class="open-status">${first.status==="near"?"종료 임박":"운영시간 내"}</span></button>`;
  };
  show(departure?"도보 경로 확인 중":"출발 위치 선택 후 거리와 도보 시간 확인");
  if (departure) {
    const {items}=await api("routes",{id:first.facility.id,origin:departure,mode:"walk"}).catch(()=>({items:[]}));
    if (version!==homeOpenVersion) return;
    const item=items[0];
    show(item?.route?`${item.route.distance.toLocaleString()}m · 도보 ${item.minutes}분`:"도보 거리와 시간 미확인");
  }
}

async function refreshOpenPharmacies() {
  try {
    const rows=await api("facilities/open");
    openPharmacies=new Map(rows.map(row=>[row.id,row.status]));
    renderOpenPharmacies();
    if (openOnly) renderMap();
  } catch {
    openPharmacies=undefined;
    homeOpenVersion++;
    $("home-open-list").innerHTML='<p class="empty-state">운영시간 정보를 불러오지 못했어요.</p>';
    if (openOnly) renderMap();
  }
}

function mapFacilities() {
  const query=$("filter-name").value.trim().toLocaleLowerCase();
  return facilities.filter(f=>filters.has(f.type)&&(!openOnly||openPharmacies?.has(f.id))&&
    (!query||`${f.name} ${f.address}`.toLocaleLowerCase().includes(query)));
}

function pickFacility(facility,focus=true) {
  if (!facility) return;
  if (selected?.id!==facility.id) activeRoute=null;
  selected=facility;
  liveMap.selectedId=facility.id;
  $("map-selected").innerHTML=facilityCard(facility,null)+
    (activeRoute?`<p class="notice">실선은 연구 보행망입니다. 출입구 연결 구간은 거리 계산에 반영했으며 현장 연결 여부를 확인해 주세요.</p>`:"");
  $("map-list").querySelector('[aria-current="true"]')?.removeAttribute("aria-current");
  $("map-list").querySelector(`[data-pick="${CSS.escape(facility.id)}"]`)?.setAttribute("aria-current","true");
  if (focus) {
    if (liveMap) liveMap.route=activeRoute?.route.points;
    liveMap?.focus(facility);
  }
}

function renderMap() {
  if (!geography || $("map").hidden) return;
  if (!liveMap) {
    liveMap = new LocalMap($("facility-map"),geography,{onFacility:pickFacility,onGrid:cell=>{
      const labels={Y_day:"주간 접근시간",Y_night:"야간 접근시간",gap:"주야간 차이",elderly:"고령인구"};
      const value=cell[plotLayer];
      modal(labels[plotLayer],`<p>${value==null?"미확인":escape(Number(value).toLocaleString("ko-KR",{maximumFractionDigits:1})+(plotLayer==="elderly"?"명":"분"))}</p><p class="muted">원본 분석 속성 · 화면 도형은 행정동 경계에 맞춘 시각화입니다.</p>`);
    }});
  }
  $("map-filters").innerHTML=`<button class="chip" type="button" id="filter-open" aria-pressed="${openOnly}">운영시간 내</button>`+Object.keys(kinds).map(key=>`<button class="chip" data-filter="${key}" type="button" aria-pressed="${filters.has(key)}">${facilityMark(key)}${kinds[key]}</button>`).join("")+
    `<select id="research-layer" aria-label="연구 격자 레이어">${[["","연구 격자 숨김"],["Y_day","주간 약국 접근시간"],["Y_night","야간 약국 접근시간"],["gap","주야간 접근시간 차이"],["elderly","고령인구 분포"]].map(([value,label])=>`<option value="${value}" ${value===plotLayer?"selected":""}>${label}</option>`).join("")}</select>`;
  liveMap.facilities=mapFacilities();
  $("filter-open").onclick=()=>{
    openOnly=!openOnly;
    renderMap();
    $("filter-open").focus();
  };
  liveMap.origin=activeRoute?.origin||origin();
  liveMap.route=activeRoute?.route.points;
  liveMap.research=grids||[];
  liveMap.layer=plotLayer;
  if (activeRoute && !activeRoute.fitted) {
    activeRoute.fitted=true;
    liveMap.fitRoute(activeRoute.route.points);
  } else liveMap.draw();
  const shown=liveMap.facilities;
  $("map-list").setAttribute("aria-busy","false");
  $("map-list").innerHTML=shown.length?`<p class="muted field">${shown.length}곳 · 이름순</p>`+
    shown.toSorted((a,b)=>a.name.localeCompare(b.name,"ko")).map(f=>`<button class="map-result" data-pick="${f.id}" type="button">${escape(f.name)}<small>${f.registration_pending?"판매 등록 확인 중":kinds[f.type]}${f.coordinate_review?" · 좌표 검토":""}</small></button>`).join("")
    :'<p class="empty-state" role="status">일치하는 시설이 없어요. 검색어나 시설 유형을 바꿔보세요.</p>';
  if (mapFocus) {
    pickFacility(mapFocus);
    mapFocus=null;
  } else if (selected) pickFacility(selected,false);
}

const examples=["머리가 아파요.","열이 나요.","소화가 잘 안 돼요.","감기약을 사고 싶어요.",
  "지금 문 연 약국을 찾고 싶어요.","부모님이 드실 약을 찾고 있어요."];
const chatPurposes={pharmacy:"약국 찾기",prescription:"처방약 조제",store:"안전상비의약품 판매점 찾기",symptoms:"증상에 맞는 구매처 찾기",medicine:"의약품 구매처 찾기"};
let chatResult, previousChatPharmacy, finishChatLocation, chatAddressChoices, chatNeedsOrigin=false, lastChatStoreQuestion, chatOriginPrompt, chatIntakePrompt;
let chatAIHistory=[];
let currentPage;

const chatAddressPattern=/(?<![가-힣\da-z])(?<address>(?:(?:[가-힣]{1,10}(?:특별자치도|특별자치시|특별시|광역시|도|시|군|구)|서울|경기|인천|부산|대전|대구|광주|울산|세종|제주)\s+){0,3}(?<road>[가-힣\d·.]+(?:대로|로|길)(?:\s*\d+번길)?)\s*(?<number>\d+(?:-\d+)?))(?![\d-])(?=\s|[.,!?()]|(?:에서|으로|로|이야|예요|입니다|이요)|$)/i;

function addressInChat(message) {
  const match=chatAddressPattern.exec(message);
  if (!match) {
    const landmark=message.match(/(?<![가-힣\d])([가-힣\d]{2,18}(?:대학교|대학|역|시청|구청|행정복지센터))\s*(?=앞|근처|에서|옆|출발|[.!?]*$)/);
    return landmark?{query:landmark[1],landmark:true}:null;
  }
  if (/^\s*(?:까지|말고|근처의|에 있는)/.test(message.slice(match.index+match[0].length))) return null;
  if (/(?:약국|편의점|도착지|목적지)(?:의)?\s*주소(?:는|가|를|:)?\s*$/.test(message.slice(0,match.index))) return null;
  const {address,road,number}=match.groups;
  return {query:address.trim().replace(/\s+/g," "),building:`${road.replace(/\s+/g,"")} ${number}`};
}

function asksForGPS(message) {
  const text=message.toLowerCase().replace(/\s+/g,"");
  if (/^(?:위치)?수신(?:해줘|해주세요|해줄래)[.!?]*$/.test(text)) return true;
  const position="(?:내(?:현재)?위치|현재위치|지금(?:내|의)?위치|현위치|gps)";
  const skip=new RegExp(position+"(?:를|은|는)?(?:말고|(?:쓰|보|수신|확인|사용|공유|요청|가져오)지(?:말|마)|(?:수신|확인|사용|공유|요청)하지(?:말|마))");
  if (skip.test(text)) return false;
  return new RegExp("^"+position+"[.!?]*$|"+position+
    "(?:에서|기준|로출발|(?:를|좀|지금|바로)*(?:확인|수신|사용|읽어|찾아|가져와|가져오|받아|봐|잡아|켤|켜|알려)(?:해|줘|주세요|줄|봐|\\?))").test(text);
}

function renderChatConditions() {
  const ready=Boolean(chatState.purpose&&!chatState.urgent&&chatState.safety_status!=="pending");
  const move=chatState.mode==="drive"?"자동차":chatState.mode==="walk"?"도보":ready?"선택 전":"";
  const route=chatState.mode==="drive"?"시설 위치 · 직선거리":chatState.mode==="walk"?`${(routeProfiles[chatState.route_profile]||routeProfiles.fastest).label} · ${chatSpeed()}m/s`:"";
  const place=chatNeedsOrigin?"새 출발 위치 확인 필요":origin()?(demo?"시연 · ":"")+originLabel():chatState.location_hint?`${chatState.location_hint} · 위치 지정 필요`:"";
  const time=chatState.departure?displayTime(chatState.departure):demo?displayTime(demo.departure+"+09:00"):ready?"지금 출발":"";
  const fields=[
    ["이용 대상",chatState.patient],["복용자 연령대",chatState.age!=null?`${chatState.age}세`:chatState.age_group],
    ["필요한 도움",chatState.store_intent?"약국과 등록 편의점 찾기":chatPurposes[chatState.purpose]],["의약품·증상",[...new Set([chatState.medicine,chatState.symptoms,chatState.medicine_category].filter(Boolean))].join(" · ")],
    ["출발 위치",place],["이동수단",move],["경로 설정",route],["출발 예정",time],
    ["구매자",chatState.purchaser_elementary?"초등학생":chatState.purchaser_age===11?"12세 미만":chatState.purchaser_age!=null?`${chatState.purchaser_age}세`:chatState.purchaser_12_plus?"12세 이상":chatState.purchaser],
    ["이동자",chatState.traveler||chatState.visitor],
    ["선호 시설",kinds[chatState.facility_preference]],
  ];
  const known=fields.filter(([,value])=>Boolean(value));
  $("chat-conditions-empty").hidden=known.length>0;
  $("chat-conditions").innerHTML=known.map(([label,value])=>`<div><dt>${label}</dt><dd>${escape(value)}</dd></div>`).join("");
  $("chat-confirm").hidden=!ready;
  $("chat-to-conditions").hidden=!ready&&!chatMobile.matches;
  $("chat-search").disabled=!ready||!origin()||chatBusy||chatNeedsOrigin;
}

const scrollChat=()=>requestAnimationFrame(()=>{
  const scroller=$("chat-scroll");
  scroller.scrollTop=scroller.scrollHeight;
});
const chatIntakeOptions={
  patient:{question:"약은 누가 드실 예정인가요?",answers:["본인","가족 또는 지인",["아직 모르겠어요","복용자는 아직 모르겠어요"]]},
  age:{question:"약을 드실 분의 연령대는 어떻게 되나요?",answers:[
    ...ageOptions.map(([value])=>[value,`복용자 연령대는 ${value==="65세 이상 고령자"?"고령자":value}예요`]),
    ["잘 모르겠어요","복용자 연령대는 잘 모르겠어요"],
  ]},
  mode:{question:"어떤 방법으로 이동하실 예정인가요?",answers:["도보","자동차"]},
};

function showChatIntake(field) {
  if (chatIntakePrompt?.isConnected&&chatIntakePrompt.dataset.field===field) return;
  chatIntakePrompt?.remove();
  const {question,answers}=chatIntakeOptions[field];
  const actions=document.createElement("div");
  actions.className="chips";
  actions.dataset.field=field;
  for (const option of answers) {
    const [label,message]=Array.isArray(option)?option:[option,option];
    const control=document.createElement("button");
    control.type="button";
    control.className="button quiet";
    control.textContent=label;
    control.onclick=()=>{
      if (chatBusy) return;
      $("message").value=message;
      $("chat-form").requestSubmit();
    };
    actions.append(control);
  }
  bubble(question).append(actions);
  chatIntakePrompt=actions;
}
const composer=$("chat-composer");
const updateComposerPosition=()=>{
  const viewport=window.visualViewport;
  const keyboard=viewport?Math.max(0,window.innerHeight-viewport.height-viewport.offsetTop):0;
  $("chat").style.setProperty("--chat-keyboard",`${keyboard}px`);
};
window.visualViewport?.addEventListener("resize",updateComposerPosition);
window.visualViewport?.addEventListener("scroll",updateComposerPosition);
new ResizeObserver(updateComposerPosition).observe(composer);

function bubble(message,role="assistant") {
  $("chat-welcome").hidden=true;
  const item=document.createElement("div");
  item.className="chat-message "+role;
  const avatar=document.createElement("span");
  avatar.className="chat-avatar";avatar.innerHTML='<i class="icon icon-chat"></i>';
  avatar.setAttribute("aria-hidden","true");
  const content=document.createElement("div");
  content.className="chat-message-copy";
  const author=document.createElement("span");author.className="chat-author";
  author.textContent=role==="user"?"나":"NightCare";
  const text=document.createElement("p");text.className="bubble";text.textContent=message;
  content.append(author,text);item.append(avatar,content);$("chat-log").append(item);
  scrollChat();
  return content;
}

function clearChatAddressChoices() {
  chatAddressChoices?.actions.remove();
  chatAddressChoices=null;
}

function applyChatAddress(point) {
  const label=point.place?`${point.name} · ${point.label}`:point.label;
  setOrigin(point,label);
  bubble(`${label}에서 출발할게요.${chatState.purpose?"":" 어떤 증상이나 어떤 종류의 약을 찾으세요?"}`);
}

async function findChatAddress(address,isCurrent) {
  clearChatAddressChoices();
  chatNeedsOrigin=true;
  clearChatResults();
  const results=await api("geocode",{kind:address.landmark?"landmark":"address",query:address.query});
  if (!isCurrent()) return false;
  if (!results.length) {
    chatOriginPrompt=null;
    showChatOriginOptions(address.landmark?"그 장소를 찾지 못했어요. 주소를 입력하거나 지도에서 위치를 선택해 주세요.":
      "주소를 찾지 못했어요. 시·구와 건물번호를 함께 적거나 지도에서 선택해 주세요.");
    return false;
  }
  const normalized=value=>value.replace(/^경기도 /,"경기 ");
  const fullMatches=address.landmark?results.filter(result=>result.name===address.query||
    result.name.replace(/\s+(?:수인분당선|글로벌캠퍼스)$/g,"")===address.query):
    results.filter(result=>normalized(result.label)===normalized(address.query) ||
      /(?:시|군|구)\s/.test(address.query) && result.label.endsWith(` ${address.query}`));
  if (address.landmark) results.forEach(result=>{result.place=true;});
  const matches=fullMatches.length?fullMatches:address.landmark?results:
    results.filter(result=>addressInChat(result.label)?.building===address.building);
  const hasRegion=address.landmark||address.query.replace(/\s+/g,"")!==address.building.replace(/\s+/g,"");
  if (matches.length===1&&(!hasRegion||fullMatches.length===1)) {
    applyChatAddress(matches[0]);
    return true;
  }
  const choices=(matches.length?matches:results).slice(0,5);
  const content=bubble(address.landmark?"출발할 장소를 골라 주세요. 번호로 답해도 돼요.":
    "출발할 주소를 골라 주세요. 번호로 답해도 돼요. 찾는 주소가 없다면 시·구까지 적어 주세요.");
  const actions=document.createElement("div");
  actions.className="chat-address-choices";
  choices.forEach((point,index)=>{
    const choice=document.createElement("button");
    choice.type="button";
    choice.className="map-result";
    choice.textContent=`${index+1}. ${point.label}${point.name?` · ${point.name}`:""}`;
    choice.onclick=()=>{
      if (chatBusy || chatAddressChoices?.actions!==actions) return;
      applyChatAddress(point);
      searchChat();
    };
    actions.append(choice);
  });
  content.append(actions);
  chatAddressChoices={actions,choices};
  scrollChat();
  return false;
}

function showChatOriginOptions(message="어디서 출발하세요? 주소나 가까운 역·건물 이름을 적어도 돼요.") {
  if (chatOriginPrompt?.isConnected) return;
  const content=bubble(message);
  const actions=document.createElement("div");actions.className="chips";
  actions.innerHTML=button("현재 위치 사용","data-chat-gps")+button("지도에서 선택","data-chat-map")+button("주소 입력","data-chat-address");
  content.append(actions);chatOriginPrompt=actions;
  actions.querySelector("[data-chat-gps]").onclick=()=>{
    if (chatBusy||chatState.urgent||chatState.safety_status==="pending") return;
    finishChatLocation?.("현재 위치 요청을 닫았어요.");
    chatNeedsOrigin=true;clearChatResults();showChatLocationRequest();renderChatConditions();
  };
  actions.querySelector("[data-chat-map]").onclick=()=>{
    if (!chatBusy&&!chatState.urgent&&chatState.safety_status!=="pending") locationWidget(false,2,searchChat);
  };
  actions.querySelector("[data-chat-address]").onclick=()=>{
    if (!chatBusy&&!chatState.urgent&&chatState.safety_status!=="pending") locationWidget(false,1,searchChat);
  };
  scrollChat();
}

function showChatLocationRequest() {
  const available=canUseGPS();
  const content=bubble(available?"현재 위치를 출발점으로 사용할까요?":gpsUnavailable());
  const actions=document.createElement("div");
  actions.className="chips";
  actions.innerHTML=(available?button("동의하고 현재 위치 받기","data-location-allow","primary"):"")+
    button("주소·지도에서 선택","data-location-manual")+button("취소","data-location-cancel");
  const status=document.createElement("p");
  status.className="muted";
  status.setAttribute("role","status");
  content.append(actions,status);
  const allow=actions.querySelector("[data-location-allow]");
  const manual=actions.querySelector("[data-location-manual]");
  const finish=message=>{
    actions.remove();
    status.textContent=message;
    finishChatLocation=null;
  };
  finishChatLocation=finish;
  const isActive=()=>finishChatLocation===finish&&content.isConnected&&!$("chat").hidden;
  if (allow) allow.onclick=async()=>{
    if (!isActive()) return;
    allow.disabled=true;
    status.textContent="현재 위치를 확인하고 있어요.";
    try {
      const position=await currentPosition(isActive);
      if (!position) return;
      finish("현재 위치를 출발점으로 설정했어요."+(position.accuracy>75?" "+gpsAccuracyNote:""));
      setOrigin(position.point,position.label);
      if (chatState.purpose) searchChat();
      else {bubble("어떤 약이나 약국을 찾으시나요?");$("message").focus();}
    } catch(error) {
      if (isActive()) {
        status.textContent=gpsError(error);
        allow.disabled=false;
        manual.focus();
      }
    }
  };
  manual.onclick=()=>{
    finish("이 채팅에 도로명과 건물번호를 적어 주세요. 지도에서 위치를 찍을 수도 있어요.");
    const mapButton=document.createElement("button");
    mapButton.type="button";mapButton.className="button quiet";mapButton.textContent="지도에서 선택";
    mapButton.onclick=()=>locationWidget(false,2,()=>{
      bubble("지도에서 고른 곳을 출발점으로 설정했어요.");
      searchChat();
    });
    content.append(mapButton);
    $("message").focus();scrollChat();
  };
  actions.querySelector("[data-location-cancel]").onclick=()=>{
    finish("현재 위치 요청을 취소했어요.");
    $("message").focus();
  };
  (allow||manual).focus();
  scrollChat();
}
function clearChatResults(keepSummary=true) {
  chatResult=null;
  const root=$("chat-results");
  if (!root) return;
  disposeResultMap(root);
  if (!keepSummary) {root.remove();return;}
  const summary=document.createElement("ul");
  summary.className="chat-result-summary";
  root.querySelectorAll(".chat-facility").forEach(card=>{
    const item=document.createElement("li");
    item.textContent=`${card.querySelector("strong").textContent} · ${card.querySelector(".chat-facility-metrics").textContent}`;
    summary.append(item);
  });
  root.replaceWith(summary);
}

function showChatResults(result) {
  if (result.urgent) {
    bubble("응급상황이 의심되면 즉시 119에 연락하세요.");
    const notice=document.createElement("div");notice.innerHTML=urgentHTML();$("chat-log").append(notice);
    scrollChat();
    return;
  }
  if (result.safety_question) {bubble(result.safety_question);return;}
  const pharmacies=result.items.filter(operatingPharmacy);
  const stores=result.items.filter(item=>item.status==="registration");
  const both=pharmacies.length>0&&stores.length>0;
  const pharmacyTime=result.conditions?.mode==="drive"?"현재 운영시간 내":"예상 도착 시간이 운영시간 내인";
  const intro=both?`${pharmacyTime} 약국과 안전상비의약품 등록 편의점을 찾았어요.`:
    stores.length?`지정된 ${result.related_medicine_category}를 취급할 수 있는 등록 편의점을 찾았어요.${result.store_only?"":" 이번 도착 시간에 운영이 확인된 약국은 없어요."}`:
    pharmacies.length?`${pharmacyTime} 약국을 찾았어요. 방문 전에 전화로 확인해 주세요.`:
    result.failure?fail[result.failure]:"예상 도착 시간에 운영이 확인된 약국이 없어요. 출발 시간을 바꿔 다시 찾아볼 수 있어요.";
  const content=bubble(intro);
  if (!pharmacies.length&&!stores.length) return;
  const root=document.createElement("div");root.id="chat-results";
  const card=({facility,route,minutes,status,now_status,arrival,failure,straight,purchase_class})=>{
    const tel=facility.phone?.replace(/[^0-9+]/g,"");
    const metrics=route?`도보 약 ${Math.ceil(minutes)}분 · ${Math.round(route.distance).toLocaleString()}m`:
      `직선거리 ${Math.round(straight).toLocaleString()}m · ${fail[failure]||"도보 경로 미계산"}`;
    const current={scheduled:"운영시간 내",near:"운영 종료 임박",outside:"운영시간 밖",conflict:"운영시간 자료 불일치"}[now_status]||"운영 여부 미확인";
    const reason=facility.type==="store"?purchaseLabels[purchase_class]:recommendationReason[status];
    return `<article class="chat-facility"><p class="muted">${escape(kinds[facility.type])}</p><strong>${escape(facility.name)}</strong>
      ${facility.type!=="store"?`<p class="muted">현재 ${escape(current)} · 자료 기준</p>`:""}<p>${escape(statusText[status])}</p>
      ${reason?`<p class="chat-purchase-status">${escape(reason)}</p>`:""}
      <p class="chat-facility-metrics"><i class="icon ${route?"icon-clock":"icon-pin"}" aria-hidden="true"></i> ${metrics}${arrival?` · ${shortTime(arrival)} 도착`:""}</p><p class="muted">${escape(facility.address)}</p><div class="row-actions">
      ${button("지도 보기",`data-chat-map="${escape(facility.id)}"`)}
      ${route?button("이동경로 보기",`data-chat-route="${escape(facility.id)}"`):""}
      ${route?"":externalDirections(facility,result.conditions)}
    ${tel?`<a class="button quiet" href="tel:${tel}">전화하기</a>`:""}</div></article>`;
  };
  const limit=both?1:3;
  const pharmacyCards=pharmacies.slice(0,limit).map(card).join("");
  const storeCards=stores.slice(0,limit).map(card).join("");
  root.innerHTML=`<div class="chat-facility-groups">${pharmacyCards?`<section class="chat-facility-list" aria-label="약국"><h3>${result.conditions?.mode==="drive"?"현재 운영시간 내 약국":"도착 시간에 운영하는 약국"}</h3>${pharmacyCards}</section>`:""}
    ${storeCards?`<section class="chat-facility-list chat-facility-stores" aria-label="안전상비의약품 등록 편의점"><h3>안전상비의약품 등록 편의점</h3>${storeCards}<p class="muted">${escape(storeNotice(result))}</p></section>`:""}</div>
    <details class="chat-result-detail"><summary>전체 결과와 지도 보기</summary>${renderResults(result)}</details>`;
  content.append(root);
  content.classList.add("chat-result-message");
  const details=root.querySelector("details");
  details.addEventListener("toggle",()=>{
    if (details.open&&!resultMaps.has(root)) mountResultMap(root,result);
  });
  root.querySelectorAll("[data-chat-route], [data-chat-map]").forEach(control=>{
    control.onclick=()=>{
      const id=control.dataset.chatRoute||control.dataset.chatMap;
      const item=result.items.find(row=>row.facility.id===id);
      if (item&&item.facility.type!=="store") previousChatPharmacy=id;
      if (control.dataset.chatRoute&&item?.route) {
        walkPreview(item,{...result.conditions,departure:result.departure},result.demo);
        return;
      }
      details.open=true;
      if (resultMaps.has(root)) selectResultFacility(root,id);
      else mountResultMap(root,result,id);
      const heading=$("chat-result-map-title");
      heading?.focus();
    };
  });
  requestAnimationFrame(()=>{
    if (!content.isConnected) return;
    const scroller=$("chat-scroll");
    scroller.scrollTop+=content.closest(".chat-message").getBoundingClientRect().top-scroller.getBoundingClientRect().top-12;
  });
}
function setChatBusy(busy,message="") {
  chatBusy=busy;
  $("chat-pending").hidden=!busy||!message;
  if (busy&&message) $("chat-pending").textContent=message;
  syncChatComposer();
  renderChatConditions();
  if (busy) scrollChat();
}
function syncChatComposer() {
  const input=$("message");
  input.style.height="auto";
  if (input.scrollHeight) input.style.height=`${input.scrollHeight}px`;
  const message=input.value.trim();
  $("chat-form").querySelector("button").disabled=chatBusy||!message;
  $("chat-address-notice").hidden=!addressInChat(message);
}
function resetChat() {
  chatIntakePrompt=null;
  previousChatPharmacy=null;
  finishChatLocation=null;
  chatAIHistory=[];
  chatOriginPrompt=null;
  lastChatStoreQuestion=null;
  clearChatAddressChoices();chatNeedsOrigin=false;
  $("chat-ai-opt-in").checked=false;
  requestSequence=(requestSequence||0)+1;chatState={};
  clearChatResults(false);$("chat-log").replaceChildren();$("message").value="";
  $("chat-search-error").textContent="";
  $("chat-search").textContent="조건에 맞는 시설 찾기";
  const picker=$("chat-origin-picker");
  $("chat-origin-details").open=false;
  disposeOriginMap(picker);picker.replaceChildren();
  $("chat-welcome").hidden=false;
  setChatBusy(false);
}
const aiProviderLabel=()=>({gemini:"Google Gemini",ollama:"Ollama Cloud",xai:"Grok",openai:"OpenAI",groq:"GroqCloud"}[config?.ai_provider]||"생성형 AI");
function updateAIStatus(notice="",source="") {
  if (config?.chat!=="optional_ai") return;
  const provider=aiProviderLabel();
  const billingRequired=notice.includes("HTTP 402");
  $("chat-ai-status").textContent=notice ?
    provider+(billingRequired?" · 결제 확인 필요":" · 기본 검색으로 전환") :
    source==="ai"?provider+" 검색 조건 처리":source==="safety_rules"?"안전 규칙 우선":source==="rules"?"기본 검색":provider+" 설정됨";
  if (billingRequired) $("chat-ai-opt-in").checked=false;
}

function displayMedicineInfo(data) {
  const info=data.medicine_info, product=data.medicine_product;
  if (!info&&!product) return;
  const content=bubble(info?`${info.label} 관련 일반의약품 정보예요. ${info.text}`:"식약처에서 확인한 제품 허가정보예요.");
  const sourceLink=url=>url&&/^https:\/\/(?:nedrug\.mfds\.go\.kr|www\.mohw\.go\.kr)\//.test(url)?
    `<a class="text-link" href="${escape(url)}" target="_blank" rel="noopener noreferrer">공식 정보 보기 ↗</a>`:"";
  const extra=document.createElement("div");extra.className="chat-medicine-info";
  extra.innerHTML=product?`<details class="chat-result-detail"><summary>제품 허가정보 · ${escape(product.name)}</summary><p>${escape(product.use)}</p><p>${escape(product.caution)}</p>${sourceLink(product.source)}</details>`:
    sourceLink(info.source);
  if (extra.hasChildNodes()) content.append(extra);
  if (data.consultation_note) bubble(data.consultation_note);
  scrollChat();
}
function focusChatConditions() {
  const dialog=$("chat-conditions-dialog");
  if (chatMobile.matches&&!dialog.open) {
    dialog.append($("chat").querySelector(".conditions-panel"));
    dialog.showModal();
  }
  if (!origin()&&!$("chat-confirm").hidden) $("chat-origin-details").open=true;
  $("chat-conditions-title").focus();
}
$("chat-conditions-dialog").addEventListener("close",event=>{
  if (!event.currentTarget.open) $("chat").querySelector(".chat-layout").append(event.currentTarget.querySelector(".conditions-panel"));
});
chatMobile.addEventListener("change",event=>{
  if (!event.matches) $("chat-conditions-dialog").close();
  renderChatConditions();
});

function mountMedicineLookup(root, applyMedicine) {
  root.innerHTML=`<form class="medicine-form"><label>제품명<input type="search" name="query" placeholder="제품명의 일부를 입력하세요" minlength="2" maxlength="60" required></label><button class="button primary" type="submit">제품 검색</button></form><p class="muted">개인 정보, 증상 또는 주소는 입력하지 마세요. 이 조회는 개인별 복용 상담을 제공하지 않아요.</p><div class="medicine-results" aria-live="polite"></div>`;
  const form=root.querySelector("form"), results=root.querySelector(".medicine-results");
  form.onsubmit=async event=>{
    event.preventDefault();
    const submit=form.querySelector("button");
    submit.disabled=true;
    results.textContent="공식 제품 정보를 확인 중이에요.";
    try {
      const {sources}=await api("medicines",{query:form.elements.query.value});
      results.innerHTML=sources.map(source=>`<section><h2><a href="${escape(source.url)}" target="_blank" rel="noopener">${escape(source.name)}</a></h2>${
        source.error?'<p class="muted">현재 이 자료를 불러올 수 없어요.</p>':
        source.items.length?source.items.map(item=>`<article><strong>${escape(item.name)}</strong><p class="muted">${escape(item.maker)}${item.classification?" · "+escape(item.classification):""}</p>${
          item.purpose||item.caution?`<details><summary>효능과 주의사항</summary><p>${escape(item.purpose)}</p><p>${escape(item.caution)}</p></details>`:""}${
          applyMedicine?button("이 제품 선택",`data-medicine-name="${escape(item.name)}"`):""}</article>`).join(""):'<p class="muted">일치하는 제품이 없어요.</p>'}</section>`).join("");
    } catch (error) {results.textContent=error.message;}
    finally {submit.disabled=false;}
  };
  root.onclick=event=>{
    const name=event.target.closest("[data-medicine-name]")?.dataset.medicineName;
    if (name) applyMedicine?.(name);
  };
}

function serviceInfo() {
  modal("NightCare 서비스 정보",`<div class="service-info-links"><a class="button quiet" data-close-info href="#research">연구 소개 <span aria-hidden="true">→</span></a>
    ${button("데이터 출처 및 이용 안내",'data-widget="about"')}
    <a class="button quiet" href="https://www.e-gen.or.kr/egen/main.do" target="_blank" rel="noopener">응급의료포털 <span aria-hidden="true">↗</span></a>
    <a class="text-link" data-close-info href="#night-info">공공심야약국과 시연 모드</a></div>`);
}

document.addEventListener("click",event=>{
  const node=event.target.closest("button");
  if (!node) return;
  if ("chatRun" in node.dataset) searchChat();
  const {widget,choice:key,value,goto,edit,details,pick,filter,resultFacility,mapFocus:focusId,symptom}=node.dataset;
  if (widget==="service-info") serviceInfo();
  if (widget==="install-guide") modal("홈 추가 방법",$("install-guide-template").innerHTML);
  if (widget==="medicine-lookup") {
    modal("공식 의약품 정보",'<div id="wizard-medicine-lookup"></div>');
    mountMedicineLookup($("wizard-medicine-lookup"),name=>{
      wizard.medicine=name;
      wizard.knowsMedicine=true;
      $("dialog").close();
      renderWizard();
      $("medicine-input")?.focus();
    });
  }
  if (widget==="location"||widget==="demo") locationWidget(widget==="demo",Number(node.dataset.locationTab||0));
  if (widget==="about") modal("데이터 출처 및 이용 안내",`
    <p>약국은 국립중앙의료원 전국 약국 정보 조회 서비스 2026-12-02 자료와 성남시 공공심야약국 지정 자료를 사용해요.</p>
    <p>판매점은 행정안전부 인허가 자료에서 성남시 수정구 영업 중 등록 건을 사용해요.${config?.stats?.store_registry?` ${escape(config.stats.store_registry.checked_on)} 반영. 원본에서 가장 최근 수정된 등록 건은 ${escape(config.stats.store_registry.latest_record_update)} 자료예요.`:""}</p>
    ${config?.stats?.store_registry?.reviewed_on?`<p>${escape(config.stats.store_registry.reviewed_on)} 지도 대조를 반영했어요. 폐업·미운영·영업종료 ${config.stats.store_registry.excluded_after_review}곳을 제외했어요. 새 상호의 판매 등록을 확인 중인 ${config.stats.store_registry.registration_pending}곳은 지도에서 위치를 확인할 수 있어요.</p>`:""}
    ${config?.stats?.store_registry?.prior_coordinates?`<p>원본에 좌표가 없는 ${config.stats.store_registry.prior_coordinates}곳은 같은 상호와 주소의 기존 공공 좌표를 사용해요.</p>`:""}
    <p>예상 도착 시각을 요일별·공휴일 운영시간에 대조해요. 실제 영업과 재고, 조제 가능 여부는 방문 전에 확인해 주세요.</p>
    <div class="chips">
      <a class="button quiet" href="https://www.mohw.go.kr/menu.es?mid=a10702040200" target="_blank" rel="noopener">안전상비의약품 판매제도</a>
      <a class="button quiet" href="${officialStoreList}" target="_blank" rel="noopener noreferrer">수정구 판매점 공식 목록</a>
      <a class="button quiet" href="${storeDataSource}" target="_blank" rel="noopener noreferrer">판매점 인허가 자료</a>
      ${node.closest("#primary-nav")?"":button("서비스 정보로 돌아가기",'data-widget="service-info"')}
    </div>`);
  if (symptom) {
    if (symptom==="known") wizard.knowsMedicine=!wizard.knowsMedicine;
    else wizard.symptoms=symptomPressed(symptom)?wizard.symptoms.filter(s=>s!==symptom):[...wizard.symptoms,symptom];
    wizard.urgent=null;
    $("wizard-error").textContent="";
    syncSymptoms();
  }
  if (key) {
    if (key==="patient"&&wizard.patient!==value) wizard.age="";
    if (key==="buyerRelation"&&wizard.buyerRelation!==value) {
      wizard.purchaser="";
      wizard.inheritedBuyer=null;
      wizard.buyerRelation=value;
      renderWizard();
      return;
    }
    if (key==="urgent") wizard.urgent=value==="true";
    else wizard[key]=value;
    if (key==="walk"&&["adult","slow"].includes(value)) wizard.speed=value==="slow"?.7:1.2;
    $("wizard").querySelectorAll(`[data-choice="${key}"]`).forEach(option=>{
      option.setAttribute("aria-pressed",option===node);
    });
    if (key==="walk") {
      $("walk-speed-field").hidden=value!=="custom";
      $("speed").value=Number.isFinite(wizard.speed)?wizard.speed:"";
    }
    if (key==="when") $("depart-field").hidden=value!=="date";
    $("wizard-error").textContent="";
    if (key==="urgent") syncSymptoms();
    else if (key==="traveler"||key==="mode") renderWizard();
    else syncWizardNext();
  }
  if (searchBusy&&(edit||goto||"prev" in node.dataset)) return;
  if ("prev" in node.dataset) {
    if (editing) {
      ({wizard,actualOrigin,demo}=editing);
      editing=null;step="summary";syncOrigin();
    } else {
      const keys=wizardKeys();
      step=keys[keys.indexOf(step)-1];
    }
    renderWizard(true);
  }
  if ("next" in node.dataset) next();
  if (goto) {wizardResult=null;editing=null;step=goto;renderWizard(true);}
  if (edit) {editing={wizard:{...wizard},actualOrigin,demo};wizardResult=null;step=edit;renderWizard(true);}
  if (node.dataset.productChoice) {
    wizard.medicine=node.dataset.productChoice;
    $("medicine-input").value=wizard.medicine;
    $("medicine-input").focus();
    syncProductChoices();
    syncWizardNext();
  }
  if (details) showDetails(lookup.get(details));
  if (resultFacility) {
    const root=node.closest("#wizard,#chat-results");
    const result=resultMaps.get(root)?.result;
    const item=result?.items.find(row=>row.facility.id===resultFacility);
    if (item?.route) walkPreview(item,{...result.conditions,departure:result.departure},result.demo);
    else selectResultFacility(root,resultFacility,true);
  }
  if ("retryWalk" in node.dataset) {
    if (node.closest("#wizard")) {
      wizard.mode="walk";wizard.route_profile="fastest";wizardResult=null;step="summary";renderWizard(true);
      next();
    } else {
      chatState.mode="walk";chatState.route_profile="fastest";renderChatConditions();$("chat-search").click();
    }
  }
  if ("repickOrigin" in node.dataset) {
    if (node.closest("#wizard")) {
      editing={wizard:{...wizard},actualOrigin,demo};
      wizardResult=null;step="location";renderWizard(true,2);
    } else {
      const details=$("chat-origin-details");
      details.open=true;
      mountOriginPicker($("chat-origin-picker"),chatState.location_hint||"",2);
      details.querySelector('[aria-selected="true"]').focus();
    }
  }
  if ("chatReview" in node.dataset) focusChatConditions();
  if (focusId) {
    const facility=lookup.get(focusId);
    if (facility) {
      $("dialog").close();
      $("filter-name").value="";
      filters.add(facility.type);
      mapFocus=facility;
      if (location.hash==="#map") renderMap();
      else location.hash="map";
    }
  }
  if (pick) {pickFacility(lookup.get(pick));renderMap();}
  if (filter) {
    if (filters.has(filter)) filters.delete(filter);
    else filters.add(filter);
    renderMap();$("map-filters").querySelector(`[data-filter="${filter}"]`)?.focus();
  }
});
document.addEventListener("input",event=>{
  const key=event.target.dataset.input;
  if (key) {
    wizard[key]=event.target.type==="number"?event.target.valueAsNumber:event.target.value;
    if (key==="medicine") syncProductChoices();
    syncWizardNext();
  }
});
$("map-filters").addEventListener("change",async event=>{
  if (event.target.id!=="research-layer") return;
  plotLayer=event.target.value;
  try {if (plotLayer&&!grids) grids=await api("research/layers");}
  catch (error) {plotLayer="";modal("연구 격자",`<p>${escape(error.message)}</p>`);}
  renderMap();$("research-layer")?.focus();
});
$("filter-name").oninput=renderMap;
$("home-search").onsubmit=event=>{
  event.preventDefault();
  openOnly=false;
  Object.keys(kinds).forEach(kind=>filters.add(kind));
  $("filter-name").value=$("home-query").value.trim();
  location.hash="map";
};
$("view-open").onclick=()=>{
  openOnly=true;
  Object.keys(kinds).forEach(kind=>filters.add(kind));
  $("filter-name").value="";
  refreshOpenPharmacies();
};
$("zoom-in").onclick=()=>liveMap?.zoom(1.35);
$("zoom-out").onclick=()=>liveMap?.zoom(.74);
$("map-reset").onclick=()=>{activeRoute=null;liveMap?.reset();renderMap();};
$("home-zoom-in").onclick=()=>homeMap?.zoom(1.35);
$("home-zoom-out").onclick=()=>homeMap?.zoom(.74);
document.querySelector(".skip").onclick=event=>{event.preventDefault();$("main").focus();};
$("dialog").addEventListener("close",()=>{widgetMap?.observer.disconnect();widgetMap=null;disposeOriginMap($("dialog-origin-picker"));});
$("dialog").addEventListener("click",event=>{if (event.target.closest("[data-close-info]")) $("dialog").close();});
$("close-dialog").onclick=()=>$("dialog").close();
$("theme").onclick=event=>event.currentTarget.setAttribute("aria-pressed",document.documentElement.classList.toggle("dark"));
$("font").onclick=event=>event.currentTarget.setAttribute("aria-pressed",document.documentElement.classList.toggle("large"));
$("reset-chat").onclick=()=>resetSearch();
$("chat-to-conditions").onclick=focusChatConditions;
$("chat-origin-details").addEventListener("toggle",()=>{
  const picker=$("chat-origin-picker");
  if ($("chat-origin-details").open&&!picker.firstElementChild) mountOriginPicker(picker,chatState.location_hint||"");
});
$("message").addEventListener("input",syncChatComposer);
$("chat-ai-opt-in").addEventListener("change",()=>{if (!$("chat-ai-opt-in").checked) chatAIHistory=[];});
$("message").addEventListener("keydown",event=>{
  if (event.key==="Enter"&&!event.shiftKey&&!event.isComposing&&event.keyCode!==229) {
    event.preventDefault();
    if (!chatBusy&&$("message").value.trim()) $("chat-form").requestSubmit();
  }
});
examples.forEach(label=>{
  const node=document.createElement("button");node.className="chat-example";node.type="button";
  node.innerHTML=`<span>${escape(label)}</span><span class="chat-example-arrow" aria-hidden="true">↗</span>`;
  node.onclick=()=>{$("message").value=label;syncChatComposer();$("message").focus();};$("examples").append(node);
});
$("chat-form").onsubmit=async event=>{
  event.preventDefault();
  const input=$("message"), message=input.value.trim();
  if (!message||chatBusy) return;
  finishChatLocation?.("현재 위치 요청을 닫았어요.");
  const address=addressInChat(message);
  const locationRequested=!address&&asksForGPS(message);
  const sequence=requestSequence;
  const previousState=JSON.stringify(chatState);
  let updateSearch=false;
  const retrying=input.dataset.retry===message;
  delete input.dataset.retry;
  if (!retrying) bubble(message,"user");
  input.value="";
  if (/(?:나이|연령대).{0,12}(?:잘못|수정해\s*줘|바꾸고\s*싶|틀렸)/.test(message)&&!/(?:\d+\s*(?:세|살)|영유아|어린이|청소년|성인|고령자)/.test(message)) {
    showChatIntake("age");syncChatComposer();return;
  }
  const choice=chatAddressChoices&&/^(\d+)\s*(?:번)?[.!]?$/.exec(message);
  if (choice) {
    const point=chatAddressChoices.choices[Number(choice[1])-1];
    syncChatComposer();
    if (!point) bubble("목록에 있는 주소 번호를 골라 주세요.");
    else {applyChatAddress(point);searchChat();}
    return;
  }
  $("chat-search-error").textContent="";
  setChatBusy(true,"말씀하신 조건을 정리하고 있어요…");
  const aiOptIn=$("chat-ai-opt-in").checked&&!locationRequested&&!address;
  try {
    const departureOrigin=chatNeedsOrigin?null:origin()||null, chatDemo=demo;
    const data=await api("chat",{message,state:chatState,origin:departureOrigin,
      prepare_only:true,guided_chat:true,auto_search:!address&&!locationRequested,has_result:Boolean(chatResult),
      previous_pharmacy_id:previousChatPharmacy,demo_departure:chatDemo?.departure,ai_opt_in:aiOptIn,
      ai_history:aiOptIn?chatAIHistory:[]});
    if (sequence!==requestSequence) return;
    const previousHint=chatState.location_hint;
    chatState=data.state;
    delete chatState.origin;
    if (chatIntakePrompt?.dataset.field!==data.next_field||data.urgent||data.safety_question) chatIntakePrompt?.remove();
    const changed=JSON.stringify(chatState)!==previousState;
    if (changed||data.urgent) clearChatResults();
    updateAIStatus(data.ai_notice||"",data.ai_source||"");
    if (aiOptIn&&$("chat-ai-opt-in").checked&&["ai","fallback"].includes(data.ai_source)) chatAIHistory=[...chatAIHistory,message.slice(0,320)].slice(-3);
    if (data.ai_notice) bubble(data.ai_notice);
    if (data.store_question&&data.store_question!==lastChatStoreQuestion) bubble(data.store_question);
    lastChatStoreQuestion=data.store_question;
    displayMedicineInfo(data);
    if (data.conversation_note) bubble(data.conversation_note);
    if (data.urgent) {
      clearChatAddressChoices();
      chatOriginPrompt?.remove();
      bubble(data.message);
      const notice=document.createElement("div");notice.innerHTML=urgentHTML();$("chat-log").append(notice);
      scrollChat();
    } else if (data.safety_question) {
      clearChatAddressChoices();chatOriginPrompt?.remove();
      bubble(data.safety_question);
    } else if (data.information_only) {
      // The information above answers the request without starting a facility search.
    } else if (data.conversation_question&&!address&&!locationRequested) {
      bubble(data.conversation_question);
    } else if (address) {
      setChatBusy(true,"출발 위치를 확인하고 있어요…");
      const found=await findChatAddress(address,()=>sequence===requestSequence);
      updateSearch=found&&Boolean(chatState.purpose);
    } else if (locationRequested) {
      clearChatAddressChoices();
      chatNeedsOrigin=true;clearChatResults();
      if (!$("chat").hidden) showChatLocationRequest();
    } else if (data.next_field) {
      showChatIntake(data.next_field);
    } else if (data.result&&departureOrigin===origin()&&chatDemo===demo) {
      applyChatResults(data.result,{...data.conditions,origin:departureOrigin},chatDemo);
    } else if (chatState.purpose&&origin()&&!chatNeedsOrigin) {
      if (!data.conversation_note&&!data.medicine_info) bubble("지금 검색 조건으로 나온 결과를 확인할 수 있어요. 출발 위치나 이동 방법을 바꾸려면 채팅으로 알려주세요.");
    } else if (chatAddressChoices) {
      bubble("위 주소 목록에서 출발지를 골라 주세요. 번호를 입력해도 돼요.");
    } else if (chatState.purpose) {
      showChatOriginOptions();
    } else {
      bubble(data.message);
    }
    if (chatState.location_hint!==previousHint && $("chat-origin-details").open && !origin()) {
      disposeOriginMap($("chat-origin-picker"));
      mountOriginPicker($("chat-origin-picker"),chatState.location_hint);
    }
  } catch(error) {
    if (sequence===requestSequence) {
      const failure=bubble(error.message);
      const retry=document.createElement("button");
      retry.type="button";retry.className="button quiet chat-retry";retry.textContent="다시 보내기";
      retry.onclick=()=>{
        if (chatBusy) return;
        failure.closest(".chat-message").remove();
        input.value=message;
        input.dataset.retry=message;
        $("chat-form").requestSubmit();
      };
      failure.append(retry);
    }
  } finally {
    if (sequence===requestSequence) {
      setChatBusy(false);
      if (updateSearch) searchChat();
    }
  }
};

function applyChatResults(result,conditions,chatDemo) {
  if (result.urgent) chatState.urgent=true;
  clearChatResults();
  chatResult={...result,conditions,demo:Boolean(chatDemo),
    age:chatState.age?`${chatState.age}세`:chatState.age_group,need:chatPurposes[chatState.purpose]};
  previousChatPharmacy=result.items.find(operatingPharmacy)?.facility.id||previousChatPharmacy;
  if (result.store_restriction) bubble(storeRestriction[result.store_restriction]);
  else if (result.store_conditions_unmet&&!lastChatStoreQuestion) bubble("해당 구매 목적에 등록 판매점 지정 품목을 확인할 수 없어 약국을 먼저 찾아봤어요.");
  showChatResults(chatResult);
}

async function searchChat(){
  if (chatBusy || !chatState.purpose || !origin() || chatState.urgent || chatNeedsOrigin || chatState.safety_status==="pending") return;
  if ($("chat-conditions-dialog").open) $("chat-conditions-dialog").close();
  if (!chatState.patient) {showChatIntake("patient");return;}
  if (["symptoms","medicine","store"].includes(chatState.purpose)&&chatState.age==null&&!chatState.age_group) {showChatIntake("age");return;}
  if (!chatState.mode) {showChatIntake("mode");return;}
  const sequence=requestSequence;
  const chatDemo=demo;
  const conditions={...chatState,origin:origin(),
    departure:chatState.departure||chatDemo?.departure,facility_id:chatState.target_pharmacy_id,available_only:true};
  const control=$("chat-search");
  $("chat-search-error").textContent="";
  setChatBusy(true,"조건에 맞는 시설과 이동경로를 찾고 있어요…");control.textContent="시설 확인 중…";
  try {
    const result=await api("recommendations",conditions);
    if (sequence!==requestSequence||conditions.origin!==origin()||chatDemo!==demo) return;
    applyChatResults(result,conditions,chatDemo);
  } catch(error) {
    if (sequence===requestSequence) {
      const failure=bubble(error.message);
      failure.insertAdjacentHTML("beforeend",button("구매처 다시 찾기",'data-chat-run'));
    }
  } finally {
    if (sequence===requestSequence) {control.textContent="조건에 맞는 시설 찾기";setChatBusy(false);}
  }
}
$("chat-search").onclick=searchChat;
const clock=()=>{$("clock").textContent=shortTime(new Date());};
clock();setInterval(clock,15000);

function wizardConditions() {
  const customWalk=wizard.walk?{walk:wizard.walk,speed:wizard.speed}:
    suggestedWizardSpeed()===.7?{walk:"slow",speed:.7}:{};
  const samePatient=wizard.patient===chatState.patient;
  const symptoms=selectedSymptoms().join(", ");
  const condition={purpose:wizard.purpose||undefined,patient:wizard.patient||undefined,age_group:wizard.age||undefined,
    purchaser:wizard.buyerRelation||undefined,traveler:wizard.traveler||undefined,visitor:undefined,
    mode:wizard.mode||undefined,route_profile:wizard.route_profile,walk:undefined,speed:undefined,
    ...customWalk,buffer:wizard.buffer,facility_preference:wizard.facility_preference,
    purchaser_12_plus:wizard.purchaser==="yes"?true:undefined,
    purchaser_elementary:wizard.purchaser==="yes"?false:wizard.purchaser==="no"?true:undefined,
    departure:departure(),medicine:selectedMedicine(),symptoms,
    urgent:chatState.urgent||wizard.urgent===true,
    safety_status:wizard.urgent===false?"answered":chatState.safety_status==="pending"?"pending":undefined};
  if (samePatient&&wizard.age===wizard.fromChatAge&&chatState.age!=null) {
    condition.age=chatState.age;
    condition.age_group=undefined;
  }
  if (wizard.inheritedBuyer&&!wizard.purchaser) Object.assign(condition,wizard.inheritedBuyer);
  if (wizard.traveler===chatState.traveler) condition.traveler_age_group=chatState.traveler_age_group;
  return condition;
}

function shareWizard() {
  const conditions=wizardConditions();
  const samePurpose=conditions.purpose===chatState.purpose;
  const sameNeed=conditions.symptoms===(chatState.symptoms||"")&&conditions.medicine===(chatState.medicine||"");
  const samePatient=conditions.patient===chatState.patient;
  chatState={...(samePatient?{temperature_c:chatState.temperature_c,symptom_duration:chatState.symptom_duration,consultation_required:chatState.consultation_required}:{}),
    ...(sameNeed?{intent_id:chatState.intent_id,medicine_category:chatState.medicine_category}:{}),
    ...(samePurpose?{store_intent:chatState.store_intent,pharmacy_only:chatState.pharmacy_only}:{}),...conditions};
  guidedChatState=JSON.stringify(chatState);
  clearChatResults(false);
}

function shareChat() {
  const {purpose,patient,age_group,age,symptoms,medicine,mode,route_profile,speed,walk,facility_preference,
    safety_status,traveler,visitor,purchaser,purchaser_age,purchaser_elementary,purchaser_12_plus}=chatState;
  const group=age_group||(age==null?"":ageOptions[age<=5?0:age<=12?1:age<=18?2:age<65?3:4][0]);
  const explicitSpeed=Number.isFinite(speed);
  wizard={...defaults(),purpose:purpose||"",patient:patient||"",age:group,fromChatAge:group,
    symptoms:symptoms?["기타 증상"]:[],other:symptoms||"",knowsMedicine:Boolean(medicine),medicine:medicine||"",
    mode:mode||"",route_profile:route_profile||"fastest",facility_preference:facility_preference||"any",
    traveler:traveler||(visitor==="본인"?visitor:""),walk:walk||(explicitSpeed?"custom":""),speed:explicitSpeed?speed:walk==="slow"?.7:walk==="adult"?1.2:NaN,
    buyerRelation:purchaser||"",inheritedBuyer:{purchaser_age,purchaser_elementary,purchaser_12_plus},buffer:chatState.buffer??10,
    urgent:safety_status==="answered"?false:null,
    ...(chatState.departure?{when:"date",date:new Date(new Date(chatState.departure+(chatState.departure.length===16?"+09:00":"")).getTime()+9*3600000).toISOString().slice(0,16)}:{})};
  wizardResult=null;editing=null;step="patient";
}

function resetSearch() {
  searchGeneration++;
  actualOrigin=demo=null;
  wizard=defaults();wizardResult=null;editing=null;resultSelection=null;step="patient";
  resetChat();syncOrigin();
  if (currentPage==="chat") $("message").focus();
  if (currentPage==="guided") renderWizard(true);
}

$("guided").querySelector("[data-new-search]").onclick=resetSearch;
$("search-method").onclick=event=>{
  const entry=event.target.closest("[data-entry-method]");
  if (entry) location.hash=entry.dataset.entryMethod;
};
mountMedicineLookup($("medicine-lookup"));
resetChat();syncOrigin();routePage();
window.addEventListener("hashchange",routePage);

const startupRequests = new AbortController();
const startupTimeout = setTimeout(()=>startupRequests.abort(),12000);
try {
  [config,geography,facilities]=await Promise.all(["config","map","facilities"].map(path=>api(path,undefined,startupRequests.signal)));
  lookup=new Map(facilities.map(f=>[f.id,f]));
  if (config.chat==="optional_ai") {
    const provider=aiProviderLabel();
    updateAIStatus();
    $("chat-ai-consent").textContent=["gemini","groq"].includes(config.ai_provider)
      ?`이동수단·경로 선호처럼 정해진 검색 조건만 ${provider}에 보내는 데 동의해요. 메시지 원문과 건강·개인·위치 정보는 NightCare에서 처리해요.`
      :"현재 메시지, 동의 후 입력한 최근 메시지 최대 3개, 설정한 연령대·성별과 참여자 구분 정보를 "+provider+"에 보내 검색 조건을 파악하는 데 동의해요.";
    $("chat-ai-option").hidden=false;
  } else $("chat-ai-status").textContent="기본 검색 · AI API 미연결";
  renderHomeMap();
  refreshOpenPharmacies();
  setInterval(()=>{if (!document.hidden) refreshOpenPharmacies();},60000);
  renderMap();
} catch (error) {
  const notice=document.createElement("div");notice.className="notice data-error";notice.setAttribute("role","alert");
  notice.innerHTML='<p>시설 자료를 불러오지 못했어요.</p><button type="button" class="button quiet">다시 시도</button>';
  notice.querySelector("button").onclick=()=>location.reload();
  $("night-list").textContent="약국 목록을 불러오지 못했습니다.";
  $("night-list").setAttribute("aria-busy","false");
  $("map-list").textContent="시설 목록을 불러오지 못했습니다.";
  $("map-list").setAttribute("aria-busy","false");
  $("home-open-list").textContent="운영시간 정보를 불러오지 못했어요.";
  $("night-hours").textContent="미확인";
  $("main").prepend(notice);
} finally {
  clearTimeout(startupTimeout);
  document.documentElement.removeAttribute("data-starting");
}

api("research/statistics").then(rows=>{
  $("research-statistics").innerHTML=`<table class="research-table"><caption>연구 기준일 ${escape(rows[0]?.reference||"미확인")}</caption>
    <thead><tr><th scope="col">행정동</th><th scope="col">약국</th><th scope="col">공공심야</th><th scope="col">판매점</th></tr></thead>
    <tbody>${rows.map(row=>`<tr><th scope="row">${escape(row.name)}</th><td>${row.pharmacy_count}</td><td>${row.night_count}</td><td>${row.store_count}</td></tr>`).join("")}</tbody></table>`;
}).catch(()=>{
  $("research-statistics").textContent="연구 집계를 불러오지 못했어요.";
}).finally(()=>{
  $("research-statistics").setAttribute("aria-busy","false");
});
