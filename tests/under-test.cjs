// Where the page's code is, and what /settings.js would say with the example settings.
const fs=require('fs'),path=require('path');
const APP=path.join(__dirname,'..','app'),{desktop,laptop,time_zone}=JSON.parse(fs.readFileSync(path.join(APP,'phone-settings.example.json'),'utf8'));
module.exports={APP,SETTINGS:{desktop:'https://'+desktop.host,laptop:'https://'+laptop.host,timeZone:time_zone}};
