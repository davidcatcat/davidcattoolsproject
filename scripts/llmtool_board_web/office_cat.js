// The office pet (#3877): a small tabby cat. Pure decoration: it reads and
// writes no task data and sends no request. This file holds the cat's ten
// frames and the pure choices of what it does next (given random numbers, so
// they can be checked without a browser); office.js draws and moves it.
(function (global) {
  "use strict";
  var PX = 2.5;   // every frame at one pixel size, so the cat never changes size (Owner)
  var PAL = { e: "#3b2f3a", f: "#e9a95f", d: "#9c5a24", w: "#fff3dc", p: "#ff8fa3", t: "#ff5c8a", r: "#d63b3b", y: "#f5c542" };
  // One character a pixel, "." clear, "o" the outline. Side frames face right.
  var POSES = {
    sit: [
      "....oo........oo....",
      "...ofpo......opfo...",
      "...ofpfoooooofpfo...",
      "...offfdfddfdfffo...",
      "..offffffffffffffo..",
      "..offeeffffffeeffo..",
      "..offeefwwwwfeeffo..",
      "..odffwwwppwwwffdo..",
      "..offwwwwowowwwffo..",
      "...offwwwwwwwwffo...",
      "....orrrryyrrrro....",
      "...offfwwwwwwfffo...",
      "..offdfwwwwwwfdffo..",
      "..offffwwwwwwffffo..",
      ".oofdffwwwwwwffdfo..",
      "odofffowwoowwofffo..",
      "ofofffowwoowwofffo..",
      "odoffoowwoowwooffo..",
      "ofooowwowwoowwowwo..",
      ".ooooooooooooooooo.."
    ],
    happy: [
      "....oo........oo....",
      "...ofpo......opfo...",
      "...ofpfoooooofpfo...",
      "...offfdfddfdfffo...",
      "..offffffffffffffo..",
      "..offeeffffffeeffo..",
      "..ofeffewwwweffefo..",
      "..opffwwwppwwwffpo..",
      "..offwwwwottowwffo..",
      "...offwwwttwwwffo...",
      "....orrrryyrrrro....",
      "...offfwwwwwwfffo...",
      "..offdfwwwwwwfdffo..",
      "..offffwwwwwwffffo..",
      ".oofdffwwwwwwffdfo..",
      "odofffowwoowwofffo..",
      "ofofffowwoowwofffo..",
      "odoffoowwoowwooffo..",
      "ofooowwowwoowwowwo..",
      ".ooooooooooooooooo.."
    ],
    lick1: [
      "....oo........oo....",
      "...ofpo......opfo...",
      "...ofpfoooooofpfo...",
      "...offfdfddfdfffo...",
      "..offffffffffffffo..",
      "..offffffffffffffo..",
      "..ofeeefwwwwfeeefo..",
      "..odffwwwppwwwffdo..",
      "..offwwwwottowwffo..",
      "...offwwwttwooooo...",
      "....orrrryyrowwo....",
      "...offfwwwwwowwoo...",
      "..offdfwwwwwowwofo..",
      "..offffwwwwwoffofo..",
      ".oofdffwwwwwwffdfo..",
      "odofffowwoowwofffo..",
      "ofofffowwoowwofffo..",
      "odoffoowwoowwooffo..",
      "ofooowwowwoowwowwo..",
      ".ooooooooooooooooo.."
    ],
    lick2: [
      "....oo........oo....",
      "...ofpo......opfo...",
      "...ofpfoooooofpfo...",
      "...offfdfddfdfffo...",
      "..offffffffffffffo..",
      "..offffffffffffffo..",
      "..ofeeefwwwwfeeefo..",
      "..odffwwwppwoooodo..",
      "..offwwwwowoowwofo..",
      "...offwwwwwwowwoo...",
      "....orrrryyrowwo....",
      "...offfwwwwwoffoo...",
      "..offdfwwwwwwfdffo..",
      "..offffwwwwwwffffo..",
      ".oofdffwwwwwwffdfo..",
      "odofffowwoowwofffo..",
      "ofofffowwoowwofffo..",
      "odoffoowwoowwooffo..",
      "ofooowwowwoowwowwo..",
      ".ooooooooooooooooo.."
    ],
    scr1: [
      ".....oo........oo...",
      "....ofpo......opfo..",
      "....ofpfoooooofpfo..",
      "....offfdfddfdfffo..",
      ".oooffffffffffffffo.",
      "owwoffeeffffffeeffo.",
      "owpofeffewwwweffefo.",
      "offopffwwwppwwwffpo.",
      ".offofwwwwottowwffo.",
      ".offoffwwwttwwwffo..",
      ".offforrryyrrrro....",
      ".ofdfffwwwwwwfffo...",
      ".offfffwwwwwwfdffo..",
      ".ofdfffwwwwwwffffo..",
      ".offfffwwwwwwffdfo..",
      "..offfowwoowwofffo..",
      "..offfowwoowwofffo..",
      "..offoowwoowwooffo..",
      "..offfoowwoowwowwo..",
      "..oooooooooooooooo.."
    ],
    scr2: [
      "....oo........oo....",
      "...ofpo......opfo...",
      "...ofpfoooooofpfo...",
      "...offfdfddfdfffo...",
      "..offffffffffffffo..",
      "..offeeffffffeeffo..",
      ".oooeffewwwweffefo..",
      "owwoffwwwppwwwffpo..",
      "owpofwwwwottowwffo..",
      "offoffwwwttwwwffo...",
      ".offforrryyrrrro....",
      ".ofdfffwwwwwwfffo...",
      ".offfffwwwwwwfdffo..",
      ".ofdfffwwwwwwffffo..",
      ".offfffwwwwwwffdfo..",
      "..offfowwoowwofffo..",
      "..offfowwoowwofffo..",
      "..offoowwoowwooffo..",
      "..offfoowwoowwowwo..",
      "..oooooooooooooooo.."
    ],
    lie: [
      ".............oo....oo...",
      "............ofpo..opfo..",
      "............offooooffo..",
      "...........offdfdfdfffo.",
      "...........offfffeefffo.",
      "...ooooooooofffffeewwwo.",
      "...oofdfdfdrfffffwwwwpo.",
      "..offdfdfdfrfffffwwwwwo.",
      "..offffffffrfffffwwwwo..",
      "..offffffffywwooooooo...",
      ".oofffffffffwwwwo.......",
      "odofffffwwoofwwwwo......",
      ".ooooooooooooooooo......"
    ],
    sleep: [
      ".............oo....oo...",
      "............ofpo..opfo..",
      "...ooooooooooffooooffo..",
      "..ofdfdfdfdoffdfdfdfffo.",
      ".ofdfdfdfdfrffffffffffo.",
      "offffffffffrfffffoowwwo.",
      "odfffffffffrfffffwwwwpo.",
      "oddffffwwffyffffwwwwwwo.",
      ".oooooooooooooooooooooo."
    ],
    walk1: [
      ".............oo....oo...",
      "............ofpo..opfo..",
      ".oo.........offooooffo..",
      "ofdo.......offdfdfdfffo.",
      "ofo........offfffeefffo.",
      "odo..ooooooofffffeewwwo.",
      ".ofoofdfdfdrfffffwwwwpo.",
      "..offdfdfdfrfffffwwwwwo.",
      "..offffffffrfffffwwwwo..",
      "..offffffffywwooooooo...",
      "..offfffffffwwwo........",
      "..offoooooooofwo........",
      "..owwo......owwo........",
      "..owwo......owwo........",
      "..oooo......oooo........"
    ],
    walk2: [
      ".............oo....oo...",
      "............ofpo..opfo..",
      ".oo.........offooooffo..",
      "ofdo.......offdfdfdfffo.",
      "ofo........offfffeefffo.",
      "odo..ooooooofffffeewwwo.",
      ".ofoofdfdfdrfffffwwwwpo.",
      "..offdfdfdfrfffffwwwwwo.",
      "..offffffffrfffffwwwwo..",
      "..offffffffywwooooooo...",
      "..offfffffffwwwo........",
      "..ooooffoooffooo........",
      ".....owwo.owwo..........",
      ".....oooo.oooo..........",
      "........................"
    ]
  };
  // The pose a state shows; the two-frame ones swap by CSS.
  var SHOW = { sit: "sit", wait: "sit", ride: "sit", happy: "happy", groom: "lick1", scratch: "scr1",
    lie: "lie", sleep: "sleep", walk: "walk1", stretch: "walk1" };
  var WALK = 0.04, RUN = 0.12;   // px a ms
  var WAIT_LIFT = 30000, STRETCH = 1600, PET = 2600;
  // A stop: what the cat does next while it stays put. Lazy: sitting most, some
  // sleep (more at night and in the rest room), lying, grooming, scratching.
  function pickIdle(r, r2, night, cozy) {
    var sleep = Math.min(0.6, 0.12 + (night ? 0.25 : 0) + (cozy ? 0.15 : 0));
    if (r < sleep) return { state: "sleep", ms: 15000 + r2 * 20000 };
    if (r < sleep + 0.13) return { state: "lie", ms: 6000 + r2 * 8000 };
    if (r < sleep + 0.27) return { state: "groom", ms: 3000 + r2 * 3000 };
    if (r < sleep + 0.37) return { state: "scratch", ms: 2200 + r2 * 1800 };
    return { state: "sit", ms: 5000 + r2 * 6000 };
  }
  // After a stop ends: get up and stroll, go to the lift, or stop again.
  function afterStop(r) { return r < 0.34 ? "stroll" : r < 0.39 ? "lift" : "idle"; }
  // A stroll: a straight line to a point of the same floor, any direction;
  // mostly short, now and then half a floor; one in five is a little run.
  // box = [minX, maxX, minY, maxY] the floor's walkable area.
  function strollTo(x, y, box, far, rx, ry, rr, rrun) {
    var reach = far ? 520 : 40 + rr * rr * 600;
    return {
      x: Math.max(box[0], Math.min(box[1], x + (rx * 2 - 1) * reach)),
      y: Math.max(box[2], Math.min(box[3], y + (ry * 2 - 1) * 110)),
      run: !far && rrun < 0.2
    };
  }
  // One of the other cat floors (1 to 3; never the roof's notice board).
  function otherFloor(floor, r) {
    var others = [1, 2, 3].filter(function (f) { return f !== floor; });
    return others[Math.min(others.length - 1, Math.floor(r * others.length))];
  }
  global.OfficeCat = { PX: PX, PAL: PAL, POSES: POSES, SHOW: SHOW, WALK: WALK, RUN: RUN, WAIT_LIFT: WAIT_LIFT,
    STRETCH: STRETCH, PET: PET, pickIdle: pickIdle, afterStop: afterStop, strollTo: strollTo, otherFloor: otherFloor };
})(this);
