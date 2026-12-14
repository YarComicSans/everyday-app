"use strict";
const path = require("node:path").posix;
const ts = require("typescript");

// Anchors are literal text from CODING_STANDARDS.md. A changed or missing
// anchor disables the rule instead of silently substituting our own standard.
const RULES = [
  ["route-reexport", "Route layout", "A route file only re-exports a screen.", "violation"],
  ["screen-layout", "Screen layout", "A screen is a folder:", "review"],
  ["component-layout", "Component layout", "A component is a folder of", "review"],
  ["section-boundary", "Section boundaries", "A Section is internal to itself.", "violation"],
  ["youtube-service", "YouTube service boundary", "only the youtube service imports", "violation"],
  ["section-package", "Section-only dependencies", "A Section is internal to itself.", "violation"],
  ["parent-import", "Parent-relative imports", "Imports use `@/` for anything outside the current folder", "violation"],
  ["import-order", "Import groups", "then `@/…`, then relative.", "violation"],
  ["path-name", "File and folder naming", "Files and folders are kebab-case.", "violation"],
  ["component-name", "Component naming", "Components are PascalCase", "violation"],
  ["hook-name", "Hook naming", "hooks are `useX`", "violation"],
  ["constant-name", "Constant naming", "Constants are UPPER_SNAKE_CASE.", "review"],
  ["export-doc", "Export documentation", "Give each exported function, type and non-obvious field a one-line doc comment", "violation"],
  ["theme-spacing", "Theme spacing", "Style with the theme's `Spacing` and `useTheme()` colours.", "review"],
  ["theme-color", "Theme colors", "Style with the theme's `Spacing` and `useTheme()` colours.", "review"],
  ["disable-reason", "Immutability suppression", "with a reason (`use-watch-session.ts`)", "violation"],
  ["test-location", "Test location", "Jest tests go in `__tests__/<module>.test.ts`", "violation"],
  ["ui-snapshot", "UI snapshots", "Don't snapshot UI.", "review"],
];
const EXPECTED_POLICY_LINES = {
  "route-reexport": "- Routes live in `src/sections/<id>/routes/` and are re-exported into `src/app/` by `scripts/sections` (ADR 0001). A route file only re-exports a screen.",
  "screen-layout": "- A screen is a folder: `index.tsx` (the default-exported component), `styles.ts`, optional `helpers.ts` (pure logic), hooks (`use-*.ts`), `components/<name>/` and `__tests__/`. See `src/sections/video/screens/watch/`.",
  "component-layout": "- A component is a folder of `index.tsx` (named export), `styles.ts` (`StyleSheet.create`) and `types.ts` (`<Name>Props`). Shared components are in `src/components/`, primitives in `src/base/`, shared hooks in `src/hooks/`.",
  "section-boundary": "- A Section is internal to itself. Code outside it uses only `@/sections/generated/enabled`, and only the youtube service imports `youtubei.js`. ESLint enforces both.",
  "youtube-service": "- A Section is internal to itself. Code outside it uses only `@/sections/generated/enabled`, and only the youtube service imports `youtubei.js`. ESLint enforces both.",
  "section-package": "- A Section is internal to itself. Code outside it uses only `@/sections/generated/enabled`, and only the youtube service imports `youtubei.js`. ESLint enforces both.",
  "parent-import": "- Imports use `@/` for anything outside the current folder and are grouped: packages, then `@/…`, then relative.",
  "import-order": "- Imports use `@/` for anything outside the current folder and are grouped: packages, then `@/…`, then relative.",
  "path-name": "- Files and folders are kebab-case. Components are PascalCase and hooks are `useX`. Constants are UPPER_SNAKE_CASE.",
  "component-name": "- Files and folders are kebab-case. Components are PascalCase and hooks are `useX`. Constants are UPPER_SNAKE_CASE.",
  "hook-name": "- Files and folders are kebab-case. Components are PascalCase and hooks are `useX`. Constants are UPPER_SNAKE_CASE.",
  "constant-name": "- Files and folders are kebab-case. Components are PascalCase and hooks are `useX`. Constants are UPPER_SNAKE_CASE.",
  "export-doc": "- Give each exported function, type and non-obvious field a one-line doc comment that says why or what, not how.",
  "theme-spacing": "- Style with the theme's `Spacing` and `useTheme()` colours. Colours over video are fixed (white on black).",
  "theme-color": "- Style with the theme's `Spacing` and `useTheme()` colours. Colours over video are fixed (white on black).",
  "disable-reason": "- The expo-video player is configured by mutating it. Disable `react-hooks/immutability` for just that line or file, with a reason (`use-watch-session.ts`).",
  "test-location": "- Jest tests go in `__tests__/<module>.test.ts` beside the module, and test public functions through `describe`/`it` sentences that state the behaviour, often citing the rule they cover.",
  "ui-snapshot": "- Prefer real logic and recorded fixtures (`__fixtures__/`) to mocks. Don't snapshot UI."
};
const MANUAL = [
  ["Domain vocabulary", "Name things with the glossary's terms", "Semantic naming and comment meaning require review."],
  ["Pure logic and unit tests", "Keep logic pure and separate", "Purity, test completeness and meaningful behavior cannot be established by syntax."],
  ["Documentation quality", "Give each exported function", "Check intent and non-obvious fields; the automatic rule only checks doc-comment presence."],
  ["Theme exceptions", "Colours over video are fixed", "Determine whether literal colors are permitted over video."],
  ["Animation choices", "Animate with Reanimated layout animations", "Check animation semantics and whether the rule applies."],
  ["Test quality", "Prefer real logic and recorded fixtures", "Assess behavior coverage, fixture choice and mock necessity."],
  ["Import resolution and native tools", "Enforced by `npm run lint`", "Full ESLint, TypeScript type checking and Jest are separate checks, not executed by this read-only static review."],
];
const CODE = /\.(?:tsx?|jsx?|mjs|cjs)$/;
const GENERATED = /^src\/(?:sections\/generated\/|app\/\([^/]+\)\/)/;
const APP = /^src\//;
const TEST = /(?:\.test|\.spec)\.[jt]sx?$/;
const COMPONENT = /(?:^src\/(?:components|base)\/[^/]+|\/components\/[^/]+)\/index(?:\.(?:ios|android|web|native))?\.tsx$/;
const SCREEN = /\/screens\/[^/]+\/index(?:\.(?:ios|android|web|native))?\.tsx$/;
const GROUP = x => x.startsWith("@/") ? 1 : x.startsWith(".") ? 2 : 0;
const section = x => /^src\/sections\/([^/]+)\//.exec(x)?.[1];
const modifiers = n => ts.canHaveModifiers(n) ? ts.getModifiers(n) || [] : [];
const exported = n => modifiers(n).some(m => m.kind === ts.SyntaxKind.ExportKeyword);
const nameOf = n => n.name && ts.isIdentifier(n.name) ? n.name.text : "";
const doc = n => !!n.jsDoc?.some(d => d.comment || d.tags?.length);
function hasJsx(n) {
  let yes = false;
  const visit = c => {
    if (ts.isJsxElement(c) || ts.isJsxSelfClosingElement(c) || ts.isJsxFragment(c)) yes = true;
    if (!yes) ts.forEachChild(c, visit);
  };
  visit(n); return yes;
}
function literal(n) {
  return n && (ts.isStringLiteralLike(n) || ts.isNumericLiteral(n) ||
    n.kind === ts.SyntaxKind.TrueKeyword || n.kind === ts.SyntaxKind.FalseKeyword);
}
function pathValid(part, last) {
  if (/^\[\[?(?:\.\.\.)?[a-zA-Z0-9_-]+\]\]?$/.test(part) || /^\([a-z0-9-]+\)$/.test(part) ||
      ["__tests__", "__fixtures__", "_layout.tsx", "_layout.ts", "+not-found.tsx", "+html.tsx"].includes(part)) return true;
  if (!last) return /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(part);
  return /^[a-z0-9]+(?:-[a-z0-9]+)*(?:\.[a-z0-9-]+)*$/.test(part);
}
function anchor(policy, fragment) {
  const lines = policy.split("\n");
  const hits = lines.map((line, i) => ({line, n:i+1})).filter(x=>x.line.includes(fragment));
  return hits.length===1 ? {line:hits[0].n, quote:hits[0].line} : null;
}
function exactAnchor(policy, expected) {
  const hits=policy.split("\n").map((quote,i)=>({quote,line:i+1})).filter(r=>r.quote===expected);
  return hits.length===1?hits[0]:null;
}
function catalog(policy) {
  return RULES.map(([id,title,fragment,severity])=>({id,title,severity, standard:exactAnchor(policy,EXPECTED_POLICY_LINES[id])}));
}
function inspect(file, text, tree, sections, rules) {
  if (!APP.test(file) || !CODE.test(file) || GENERATED.test(file)) return {findings:[], parsed:false, errors:[]};
  const source=ts.createSourceFile(file,text,ts.ScriptTarget.Latest,true);
  const lines=text.split("\n"), findings=[];
  const active=new Map(rules.filter(r=>r.standard).map(r=>[r.id,r]));
  function add(rule, node, subject, message, lineOverride) {
    const r=active.get(rule);
    if (!r) return;
    const line=lineOverride ?? (source.getLineAndCharacterOfPosition(node.getStart(source)).line+1);
    findings.push({rule, severity:r.severity, line, quote:lines[line-1]??"", subject, message});
  }
  const errors=source.parseDiagnostics.map(d=>({line:source.getLineAndCharacterOfPosition(d.start??0).line+1,message:ts.flattenDiagnosticMessageText(d.messageText," ")}));
  const parts=file.split("/"); const bad=parts.filter((p,i)=>i>0&&!pathValid(p,i===parts.length-1));
  if(bad.length) add("path-name",source,bad.join("/"),"Use kebab-case for source paths (excluding supported route and test conventions).",1);
  if(TEST.test(file)&&!parts.includes("__tests__")) add("test-location",source,"test-location","Move this Jest test into the adjacent __tests__ directory.",1);
  if(errors.length) return {findings,parsed:false,errors};
  const dir=path.dirname(file), own=section(file);
  if(COMPONENT.test(file)){
    const missing=["styles.ts","types.ts"].filter(name=>!tree.has(path.join(dir,name)));
    for(const name of missing) add("component-layout",source,name,"Check whether this component needs the documented "+name+" companion file.",1);
  }
  if(SCREEN.test(file)&&!tree.has(path.join(dir,"styles.ts"))) add("screen-layout",source,"styles.ts","Check the documented screen styles.ts companion.",1);
  if(/^src\/sections\/[^/]+\/routes\//.test(file)&&!/(?:^|\/)_layout\.[jt]sx?$/.test(file)){
    for(const n of source.statements) if(!(ts.isExportDeclaration(n)&&n.moduleSpecifier&&ts.isStringLiteral(n.moduleSpecifier)))
      add("route-reexport",n,ts.SyntaxKind[n.kind]+":"+n.getText(source).slice(0,180),"Section route should only re-export its screen; navigator layouts are excluded.");
  }
  let highest=-1;
  const imports=source.statements.filter(ts.isImportDeclaration);
  for(const n of imports){
    const spec=n.moduleSpecifier;
    if(!ts.isStringLiteral(spec)) continue;
    const v=spec.text,g=GROUP(v);
    // Side-effect imports are exempt from sorting; moving them can change behavior.
    if(n.importClause){
      if(g<highest) add("import-order",n,v,"Place package imports first, then @/ aliases, then relative imports.");
      highest=Math.max(highest,g);
    }
  }
  function importCheck(n,v){
    if(v.startsWith("../")) add("parent-import",n,v,"Use the @/ alias rather than traversing parent folders.");
    const target=v.startsWith("@/") ? "src/"+v.slice(2) : v.startsWith(".") ? path.normalize(path.join(dir,v)) : "";
    const dest=target&&section(target+"/");
    if(dest&&dest!=="generated"&&dest!==own&&sections.has(dest))
      add("section-boundary",n,v,"Do not import the internal "+dest+" Section from outside it.");
    if((v==="youtubei.js"||v.startsWith("youtubei.js/"))&&!file.startsWith("src/sections/video/services/youtube/"))
      add("youtube-service",n,v,"Import youtubei.js only inside the YouTube service.");
    if(!target) for(const [id,packages] of sections)
      if(id!==own&&packages.some(pkg=>v===pkg||v.startsWith(pkg+"/"))&&!(v==="youtubei.js"||v.startsWith("youtubei.js/")))
        add("section-package",n,v+"@"+id,"The package belongs to the "+id+" Section.");
  }
  const uiTest=TEST.test(file)&&(hasJsx(source)||imports.some(n=>ts.isStringLiteral(n.moduleSpecifier)&&/^(?:@testing-library\/react(?:-native)?|react-test-renderer)(?:\/|$)/.test(n.moduleSpecifier.text)));
  for(const n of source.statements){
    if(ts.isImportDeclaration(n)&&ts.isStringLiteral(n.moduleSpecifier)) importCheck(n.moduleSpecifier,n.moduleSpecifier.text);
    if(ts.isExportDeclaration(n)&&n.moduleSpecifier&&ts.isStringLiteral(n.moduleSpecifier)) importCheck(n.moduleSpecifier,n.moduleSpecifier.text);
    if(exported(n)&&(ts.isFunctionDeclaration(n)||ts.isTypeAliasDeclaration(n)||ts.isInterfaceDeclaration(n))){
      if(!doc(n)) add("export-doc",n,nameOf(n)||"default","Add a doc comment describing the exported function or type.");
      if(ts.isFunctionDeclaration(n)&&nameOf(n)&&hasJsx(n)&&(COMPONENT.test(file)||SCREEN.test(file))&&!/^[A-Z][A-Za-z0-9]*$/.test(nameOf(n)))
        add("component-name",n,nameOf(n),"Name exported JSX components in PascalCase.");
      if(ts.isFunctionDeclaration(n)&&/^use/i.test(nameOf(n))&&/^use-/.test(path.basename(file))&&!/^use[A-Z][A-Za-z0-9]*$/.test(nameOf(n)))
        add("hook-name",n,nameOf(n),"Name hooks useX with a capitalized suffix.");
    }
    if(ts.isVariableStatement(n)&&n.declarationList.flags&ts.NodeFlags.Const){
      for(const d of n.declarationList.declarations){
        const name=nameOf(d), init=d.initializer;
        if(name&&literal(init)&&!/^[A-Z][A-Z0-9_]*$/.test(name))
          add("constant-name",d,name,"Check whether this module-level literal is a constant requiring UPPER_SNAKE_CASE.");
        if(exported(n)&&name&&init&&(ts.isArrowFunction(init)||ts.isFunctionExpression(init))){
          if(!doc(n)) add("export-doc",n,name,"Add a doc comment describing the exported function.");
          if(hasJsx(init)&&(COMPONENT.test(file)||SCREEN.test(file))&&!/^[A-Z][A-Za-z0-9]*$/.test(name)) add("component-name",d,name,"Name exported JSX components in PascalCase.");
          if(/^use/i.test(name)&&/^use-/.test(path.basename(file))&&!/^use[A-Z][A-Za-z0-9]*$/.test(name)) add("hook-name",d,name,"Name hooks useX with a capitalized suffix.");
        }
      }
    }
  }
  function visit(n){
    if(ts.isCallExpression(n)){
      if((n.expression.kind===ts.SyntaxKind.ImportKeyword||(ts.isIdentifier(n.expression)&&n.expression.text==="require"))&&n.arguments[0]&&ts.isStringLiteral(n.arguments[0])) importCheck(n.arguments[0],n.arguments[0].text);
      if(uiTest&&ts.isPropertyAccessExpression(n.expression)&&["toMatchSnapshot","toMatchInlineSnapshot"].includes(n.expression.name.text))
        add("ui-snapshot",n,n.expression.name.text,"Check whether this snapshot covers UI rather than behavior or non-UI data.");
      if(ts.isPropertyAccessExpression(n.expression)&&n.expression.expression.getText(source)==="StyleSheet"&&n.expression.name.text==="create"){
        function styles(c){
          if(ts.isPropertyAssignment(c)&&c.initializer){
            const k=c.name.getText(source).replace(/^['"]|['"]$/g,""),v=c.initializer;
            if(/^(?:margin|padding)(?:Top|Bottom|Left|Right|Horizontal|Vertical|Start|End)?$|^(?:gap|rowGap|columnGap)$/.test(k)&&ts.isNumericLiteral(v)&&Number(v.text)!==0)
              add("theme-spacing",c,k+":"+v.text,"Check this literal spacing against the theme Spacing tokens.");
            if(/(?:[Cc]olor|^color)$/.test(k)&&ts.isStringLiteral(v)&&!["transparent","inherit","currentColor"].includes(v.text))
              add("theme-color",c,k+":"+v.text,"Check theme color usage; fixed colors over video may be intentional.");
          }
          ts.forEachChild(c,styles);
        }
        for(const arg of n.arguments) styles(arg);
      }
    }
    ts.forEachChild(n,visit);
  }
  visit(source);
  // Use the scanner's comment tokens, not raw regex matches inside string literals.
  const scanner=ts.createScanner(ts.ScriptTarget.Latest,false,ts.LanguageVariant.Standard,text);
  for(let token=scanner.scan();token!==ts.SyntaxKind.EndOfFileToken;token=scanner.scan()){
    if(token!==ts.SyntaxKind.SingleLineCommentTrivia&&token!==ts.SyntaxKind.MultiLineCommentTrivia)continue;
    const raw=scanner.getTokenText(),m=/eslint-disable(?:-next-line|-line)?\s+([^\n]*?)react-hooks\/immutability\b([^\n]*)/.exec(raw);
    if(m&&!/--\s*\S/.test(m[2])) add("disable-reason",source,raw.trim(),"Give the immutability suppression an explicit ESLint -- reason.",source.getLineAndCharacterOfPosition(scanner.getTokenPos()).line+1);
  }
  return {findings,parsed:true,errors:[]};
}
module.exports={RULES,MANUAL,CODE,APP,GENERATED,catalog,anchor,inspect,version:ts.version};
