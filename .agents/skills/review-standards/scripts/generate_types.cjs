"use strict";
// Use the installed Expo SDK's own generators without starting Metro.
const fs=require("node:fs"),path=require("node:path");
const {createRequire}=require("node:module");
async function main(){
  const root=process.cwd();
  const requireLocal=createRequire(path.join(root,"package.json"));
  const expoRequire=createRequire(requireLocal.resolve("expo/package.json"));
  const cli=expoRequire.resolve("@expo/cli/package.json");
  const cliRequire=createRequire(cli);
  const gen="build/src/start/server/type-generation/";
  const {exp}=cliRequire("@expo/config").getConfig(root);
  const env=path.join(root,"expo-env.d.ts");
  if(!fs.existsSync(env))await cliRequire("./"+gen+"expo-env.js").writeExpoEnvDTS(root);
  if(exp.experiments?.typedRoutes){
    const dir=path.join(root,".expo","types");
    fs.mkdirSync(dir,{recursive:true});
    const router=cliRequire("./build/src/start/server/metro/router.js");
    const relative=router.getRouterDirectoryModuleIdWithManifest(root,exp);
    await cliRequire("./"+gen+"routes.js").setupTypedRoutes({
      projectRoot:root,typesDirectory:dir,routerDirectory:path.join(root,relative),plugin:exp.extra?.router
    });
    // SDK generators may debounce the final write.
    const deadline=Date.now()+10000;
    while(!fs.existsSync(path.join(dir,"router.d.ts"))&&Date.now()<deadline)await new Promise(r=>setTimeout(r,100));
    if(!fs.existsSync(path.join(dir,"router.d.ts")))throw Error("Expo typed route declaration not generated.");
  }
  console.log(JSON.stringify({expoEnv:fs.existsSync(env),typedRoutes:!!exp.experiments?.typedRoutes}));
}
main().catch(e=>{console.error(e.stack);process.exitCode=1});
