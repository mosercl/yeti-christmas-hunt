'use strict';
// In sidewalk order, from the waving yeti toward the elf. Each row has one answer.
const doubleTakes = [
  {
    riddle: 'The speedboat driver borrowed a color from the yeti. Which pair matches?',
    choices: ['Antlers & scarf', 'Wheel & hat', 'Shades & hands', 'Ears & feet'],
    right: 2, hint: 'Compare the driver’s face with the yeti’s wave.',
    fact: 'Blue shades, blue hands. That reindeer has style.'
  },
  {
    riddle: 'Two red vehicles have unusual cargo. What’s on the little car’s hood and on the fire truck’s back?',
    choices: ['A bird & a tree', 'A bell & a gift', 'A bird & a gift', 'A bow & a tree'],
    right: 0, hint: 'Look above the little car’s headlights, then behind the yellow ladder.',
    fact: 'A yellow bird rides up front. A whole Christmas tree rides in back!'
  },
  {
    riddle: 'One dog pops out of a gift. Another holds a confession. What color are the box and sign, in that order?',
    choices: ['Red & green', 'Green & red', 'Red & red', 'Green & green'],
    right: 3, hint: 'Ignore the ribbon and the lettering. Compare just the backgrounds.',
    fact: 'Both are green. Only one of those dogs is on the naughty list.'
  },
  {
    riddle: 'Start with Santa’s race car number. Subtract one for each deer beside Mr. and Mrs. Claus. What’s left?',
    choices: ['21', '23', '24', '22'],
    right: 1, hint: 'Use the pair in matching red outfits across the walk. Count only the deer on their base.',
    fact: 'Car 25 minus the two reindeer makes 23.'
  },
  {
    riddle: 'A caroler holds a red songbook near the path. What does the giant snowman behind the singers wear in a different color?',
    choices: ['A scarf', 'A top hat', 'Ear warmers', 'A bow tie'],
    right: 1, hint: 'Look above the round ears, then above the giant carrot nose.',
    fact: 'Two top hats! One black, one gray with a blue band.'
  },
  {
    riddle: 'A Santa traded his snow pants for shorts. What colors are his shorts and the nearby bunny suit, in that order?',
    choices: ['Red & blue', 'Red & pink', 'Green & pink', 'Green & blue'],
    right: 2, hint: 'Look past the pig for bare knees and two tall ears.',
    fact: 'Green shorts and a pink bunny suit. A very bold dress code!'
  },
  {
    riddle: 'What’s on pirate Santa’s hat, and what’s tied below the greeting on the llama’s blanket?',
    choices: ['Skull & bow', 'Anchor & bow', 'Skull & bell', 'Anchor & star'],
    right: 0, hint: 'Look for a bony face on black, then a red knot on green.',
    fact: 'A skull and crossbones on the hat and a bright red bow on the blanket.'
  },
  {
    riddle: 'At the giant elf, multiply the number of blades on Santa’s propeller by the number of yellow feet on the penguin.',
    choices: ['3', '4', '8', '6'],
    right: 3, hint: 'Each candy-striped arm counts as one blade. The penguin has a pair of feet.',
    fact: 'Three blades times two feet. Six! You made it to the elf.'
  }
];
// Each answer yields the highlighted letter. Aliases always award the same letter.
const riddles = [
  {
    riddle: 'One pair rides in a speedboat. Another rides a duck. We keep the sun out of four eyes. What are we?',
    answer: 'Sunglasses', take: 3, aliases: ['shades','glasses','sunnies','pairs of sunglasses','sunglass','aviators'],
    hint: 'Look at the reindeer’s eyes and the face of the Santa in a striped shirt.',
    choices: ['Binoculars','Sunglasses','Snow goggles'], right: 1
  },
  {
    riddle: 'The culprit signed a confession in green. We were meant for Santa, but we never made it to midnight. What went missing?',
    answer: 'Cookies', take: 4, aliases: ['cookie','santas cookies','santas cookie','christmas cookies','chocolate chip cookies','santa cookies','biscuits'],
    hint: 'Look behind the race car for the dog wearing a sign. What did he eat?',
    choices: ['Cookies','Carrots','Marshmallows'], right: 0
  },
  {
    riddle: 'I’m built to drift down, yet I go around. Find me in blue and white on the wheels of number 25. What am I?',
    answer: 'Snowflake', take: 8, aliases: ['snowflakes','flake','flakes','snow','ice crystal','ice crystals'],
    hint: 'Look at the wheel centers. My six arms would melt on a warm mitten.',
    choices: ['Peppermint','Star','Snowflake'], right: 2
  },
  {
    riddle: 'I’m a white Christmas tree with red zigzags. You might find my twin in the snack aisle. Whose two-word name do I wear?',
    answer: 'Little Debbie', take: 0, aliases: ['debbie','little debbies','little debby','little debi','little debbie cakes','little debbie christmas tree cakes','lil debbie'],
    hint: 'Find the frosted tree by the giant snowman. Its red label starts with “Little.”',
    choices: ['Betty Crocker','Little Debbie','Dolly Madison'], right: 1
  },
  {
    riddle: 'A woolly traveler in a colorful blanket wishes you Merry Christmas twice. What language shares the blanket with English?',
    answer: 'Spanish', take: 0, aliases: ['español','espanol','en español','spanish language','castilian','castellano'],
    hint: 'The llama near the pirate ship says “Feliz Navidad.”',
    choices: ['French','Italian','Spanish'], right: 2
  },
  {
    riddle: 'I’m half of a laugh written beside a pilot. In each red pair of letters, I come before a circle. Which letter am I?',
    answer: 'H', take: 0, aliases: ['ho','ho ho','ho ho ho','aitch','letter h','h for ho'],
    hint: 'At the giant elf’s feet, look for the red letters in Santa’s famous laugh.',
    choices: ['H','O','A'], right: 0
  }
];
const passcode = 'SLEIGH';
const finalRiddle = 'Six letters, one ride. I have runners but no feet, and I fly without wings. What am I?';
const hunts = {
  kids: {label: 'Kids & family', rounds: [clues.slice(0,6),clues.slice(6)], letters: ['JINGLE','BELLS']},
  teen: {label: 'Teens', rounds: [doubleTakes], letters: ['SNOWBALL']},
  adult: {label: 'Adults', rounds: [riddles], letters: [riddles.map(q=>q.answer[q.take]).join('').toUpperCase()]}
};
